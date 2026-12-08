import ron_zilka


def test_package_has_version() -> None:
    assert isinstance(ron_zilka.__version__, str)
    assert ron_zilka.__version__
