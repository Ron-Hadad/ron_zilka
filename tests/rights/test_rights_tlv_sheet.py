from pathlib import Path
from typing import Any

import httpx
import pytest
import respx

from ron_zilka.http_client import get_with_retry
from ron_zilka.rights import tlv_sheet
from ron_zilka.rights.models import SheetIndex, SheetOption
from ron_zilka.rights.tlv_sheet import (
    BASE_URL,
    PAGE_ENCODING,
    SheetError,
    TelAvivRightsSheet,
    parse_options_page,
    report_path,
    sha256_hex,
    sheet_url,
    store_report,
)

from support import FIXTURES

OPTIONS_URL = f"{BASE_URL}/fr_meda_main.asp"
REPORT_URL = f"{BASE_URL}/fr_meda_single.asp"
OPTIONS_HTML = (FIXTURES / "tlv_rights" / "options_6212_543.html").read_bytes()


def page(variables: str) -> str:
    return f"<SCRIPT>\n{variables}\n</SCRIPT>"


def test_parse_options_page_fixture() -> None:
    index = parse_options_page(OPTIONS_HTML.decode(PAGE_ENCODING), gush=6212, helka=543)
    assert index is not None
    assert index.options == [
        SheetOption(code="1", label="בנין חדש"),
        SheetOption(code="2", label="בנין קיים"),
    ]
    assert (index.migrash, index.gush_status, index.status_code) == (None, "מוסדר", "0")
    assert index.report_helka == 543


def test_parse_options_page_with_lot_and_without_options() -> None:
    lot = parse_options_page(
        page(
            "is_migrash    = '17';\nis_status     = '0';\n"
            "is_opts       = '<SELECT><OPTION VALUE=1>בית בן קומה אחת </SELECT>';"
        ),
        gush=6628,
        helka=279,
    )
    assert lot is not None and lot.report_helka == 17
    empty = page("is_status     = 'L version=\"1.0\" encoding=\"UTF-8\"?';\nis_opts       = '';")
    assert parse_options_page(empty, gush=7000, helka=4) is None


def sheet(client: httpx.AsyncClient) -> TelAvivRightsSheet:
    return TelAvivRightsSheet(client, min_delay_seconds=0, max_delay_seconds=0)


@pytest.mark.anyio
async def test_fetches_options_and_reports() -> None:
    with respx.mock(assert_all_called=True) as router:
        router.get(OPTIONS_URL).respond(content=OPTIONS_HTML)
        report = router.get(REPORT_URL).respond(
            content=b"%PDF-1.4 fake", headers={"content-type": "application/pdf"}
        )
        async with httpx.AsyncClient() as client:
            provider = sheet(client)
            index = await provider.options(6212, 543)
            assert index is not None
            pdf = await provider.report(index, index.options[1])
    assert pdf.startswith(b"%PDF")
    params = report.calls.last.request.url.params
    assert (params["gush"], params["helka"], params["opt"], params["status"]) == (
        "6212",
        "543",
        "2",
        "0",
    )


@pytest.mark.anyio
async def test_report_uses_lot_number_and_rejects_non_pdf() -> None:
    index = SheetIndex(gush=6628, helka=279, migrash=17, options=[SheetOption(code="1", label="x")])
    with respx.mock() as router:
        route = router.get(REPORT_URL).respond(content=b"<html>error</html>")
        async with httpx.AsyncClient() as client:
            with pytest.raises(SheetError, match="not a PDF"):
                await sheet(client).report(index, index.options[0])
    assert route.calls.last.request.url.params["helka"] == "17"


@pytest.mark.anyio
async def test_server_errors_become_sheet_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    async def one_attempt(*args: Any, **kwargs: Any) -> httpx.Response:
        return await get_with_retry(*args, **{**kwargs, "attempts": 1})

    monkeypatch.setattr(tlv_sheet, "get_with_retry", one_attempt)
    with respx.mock() as router:
        router.get(OPTIONS_URL).respond(status_code=500)
        async with httpx.AsyncClient() as client:
            provider = TelAvivRightsSheet(client, min_delay_seconds=0, max_delay_seconds=0)
            with pytest.raises(SheetError):
                await provider.options(6212, 99999)


def test_storage_helpers(tmp_path: Path) -> None:
    path = store_report(tmp_path, 6212, 543, "1", b"%PDF")
    assert path == report_path(tmp_path, 6212, 543, "1") == tmp_path / "6212-543" / "opt1.pdf"
    assert path.read_bytes() == b"%PDF"
    assert len(sha256_hex(b"%PDF")) == 64
    assert sheet_url(6212, 543).endswith("fr_meda_main.asp?gush=6212&helka=543&iriaMode=internet")
