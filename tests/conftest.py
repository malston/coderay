import os

import pytest


@pytest.fixture(params=["as listed", "reversed"])
def either_walk_order(request, monkeypatch):
    """Run the test once with os.walk as the filesystem lists it and once with
    every directory's entries reversed, the way another filesystem may list
    them. A crawler that depends on scandir order gives different output in one
    of the two, whatever order this disk happens to use."""
    if request.param == "as listed":
        return
    real_walk = os.walk

    def walk(root, **kw):
        for dirpath, dirnames, filenames in real_walk(root, **kw):
            dirnames.reverse()
            yield dirpath, dirnames, filenames[::-1]

    monkeypatch.setattr(os, "walk", walk)


@pytest.fixture(autouse=True)
def isolated_pricing_config(tmp_path, monkeypatch):
    import crawl.core.pricing as pricing_module
    monkeypatch.setattr(pricing_module, "CONFIG_DIR", str(tmp_path))
    monkeypatch.setattr(pricing_module, "OVERRIDE_FILE", str(tmp_path / "pricing.json"))
    yield
