from pathlib import Path

from alembic import command
from sqlalchemy import func, select

from ron_zilka.db.engine import alembic_config, make_engine, make_session_factory
from ron_zilka.db.schema import ParcelRow, RightsReportRow


def test_downgrade_and_upgrade_keep_child_rows(tmp_path: Path) -> None:
    url = f"sqlite:///{tmp_path / 'db.sqlite3'}"
    config = alembic_config(url)
    command.upgrade(config, "head")
    engine = make_engine(url)
    sessions = make_session_factory(engine)
    with sessions() as session:
        parcel = ParcelRow(city="תל אביב יפו", gush=6212, helka=543)
        parcel.reports.append(
            RightsReportRow(option_code="1", option_label="a", pdf_path="a.pdf", pdf_sha256="0")
        )
        session.add(parcel)
        session.commit()
    engine.dispose()

    command.downgrade(config, "-1")
    command.upgrade(config, "head")

    engine = make_engine(url)
    with make_session_factory(engine)() as session:
        assert session.scalar(select(func.count()).select_from(RightsReportRow)) == 1
    engine.dispose()
