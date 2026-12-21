"""What a gateway process records about itself when it starts."""

from yapit import gateway


async def test_a_starting_gateway_records_the_commit_its_version_endpoint_reports(
    client, metrics_events, tmp_path, monkeypatch
):
    version_file = tmp_path / "version.txt"
    version_file.write_text("3f2c9e1d0b7a\n")
    monkeypatch.setattr(gateway, "VERSION_FILE", version_file)

    gateway.record_startup()

    [started] = [e for e in metrics_events() if e["event_type"] == "gateway_started"]
    assert started["data"]["commit"] == "3f2c9e1d0b7a"
    assert started["data"]["container"]
    assert (await client.get("/version")).json() == {"commit": "3f2c9e1d0b7a"}


async def test_a_gateway_built_without_a_commit_records_it_as_unknown(metrics_events, tmp_path, monkeypatch):
    monkeypatch.setattr(gateway, "VERSION_FILE", tmp_path / "absent.txt")

    gateway.record_startup()

    [started] = [e for e in metrics_events() if e["event_type"] == "gateway_started"]
    assert started["data"]["commit"] == "unknown"
