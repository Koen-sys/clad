"""Contract 39: the designer's start-up check that it is really shut in (with fake networks)."""
import errno
import socket
import sys

import pytest

from conftest import ROOT

sys.path.insert(0, str(ROOT / "designer"))
import entrypoint  # noqa: E402
import isolation  # noqa: E402

HEAD = "Iface\tDestination\tGateway\tFlags\tRefCnt\tUse\tMetric\tMask\tMTU\tWindow\tIRTT\n"
LOCAL = "eth0\t00631EAC\t00000000\t0001\t0\t0\t0\t00FFFFFF\t0\t0\t0\n"        # 172.30.99.0/24
DEFAULT = "eth0\t00000000\t01631EAC\t0003\t0\t0\t0\t00000000\t0\t0\t0\n"      # via 172.30.99.1
ADDR = {"clad": {"172.30.99.2"}, "egress-proxy": {"172.30.99.3"}}


def run(routes=HEAD + LOCAL, answering=(), refuses=True, addr=ADDR):
    asked = []

    def reach(host, port):
        asked.append((host, port))
        return (host, port) in answering or host in answering
    found = isolation.problems(routes, reach=reach, addresses=lambda h, p: addr[h], own=lambda peer: "172.30.99.4",
                               refuses=lambda h, p: refuses)
    return found, asked


def test_isolated():
    found, asked = run()
    assert found == []
    for target in [("1.1.1.1", 443), ("api.anthropic.com", 443), ("172.30.99.1", 22), ("172.30.99.1", 80),
                   ("172.30.99.1", 443), ("172.30.99.1", 8801), ("172.30.99.1", 2375)]:
        assert target in asked


@pytest.mark.parametrize("kw,text", [
    ({"routes": HEAD + LOCAL + DEFAULT}, "default route via 172.30.99.1"),
    ({"answering": [("1.1.1.1", 443)]}, "1.1.1.1:443 answers"),
    ({"answering": [("api.anthropic.com", 443)]}, "api.anthropic.com:443 answers"),
    ({"answering": ["172.30.99.1"]}, "172.30.99.1:22 answers"),           # an older engine: the host is on the network
    ({"refuses": False}, "is not the egress proxy"),
])
def test_ways_out_are_found(kw, text):
    assert any(text in p for p in run(**kw)[0])


def test_an_own_or_service_address_is_not_the_host():
    found, asked = run(answering=["172.30.99.1"], addr={"clad": {"172.30.99.1"}, "egress-proxy": {"172.30.99.3"}})
    assert found == [] and not [a for a in asked if a[0] == "172.30.99.1"]


def test_refused_counts_as_answered_and_unreachable_does_not(monkeypatch):
    def fail(error):
        def connect(*a, **kw):
            raise error
        monkeypatch.setattr(socket, "create_connection", connect)
        return isolation.reach("x", 1)
    assert fail(ConnectionRefusedError(errno.ECONNREFUSED, "")) and fail(ConnectionResetError(errno.ECONNRESET, ""))
    for e in (TimeoutError(), OSError(errno.ENETUNREACH, ""), OSError(errno.EHOSTUNREACH, ""), socket.gaierror(-3, "")):
        assert not fail(e)


def test_marker_only_when_passed(tmp_path, monkeypatch):
    marker, lines = tmp_path / "ok", []
    marker.write_text("stale")
    monkeypatch.setattr(isolation, "wait_for_services", lambda: [])
    monkeypatch.setattr(isolation, "problems", lambda routes: ["1.1.1.1:443 answers"])
    assert not isolation.check(str(marker), lines.append) and not marker.exists()
    assert "Docker Engine 28" in lines[-1] and "gateway_mode_ipv4" in lines[-1]
    monkeypatch.setattr(isolation, "problems", lambda routes: [])
    assert isolation.check(str(marker), lines.append) and marker.exists()
    monkeypatch.setattr(isolation, "wait_for_services", lambda: ["clad:8801"])
    assert not isolation.check(str(marker), lines.append) and not marker.exists()


def test_entrypoint_exits_nonzero(monkeypatch):
    monkeypatch.setattr(entrypoint.isolation, "check", lambda *a: False)
    monkeypatch.setattr(entrypoint, "seed", lambda: pytest.fail("must not get this far"))
    with pytest.raises(SystemExit) as e:
        entrypoint.main()
    assert e.value.code != 0
