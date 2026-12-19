"""The guard: exactly twelve requests are allowed, to local-network hosts only, and everything else is refused."""

import pytest

from pyezgeyser.const import CONTROL_PATHS, READ_PATHS
from pyezgeyser.errors import RequestRefused
from pyezgeyser.guard import ALLOWED_REQUESTS, check_request, is_local_address, is_loopback, lan_host

HOST = "http://192.168.1.50"


def test_allow_list_is_the_eight_reads_and_the_four_controls() -> None:
    expected = frozenset(
        {
            ("GET", "/quickStatus"),
            ("GET", "/liveData"),
            ("GET", "/data"),
            ("GET", "/api/schedules"),
            ("GET", "/wifiStatus"),
            ("GET", "/wifiData"),
            ("GET", "/cloudStatus"),
            ("GET", "/wifiScanResult"),
            ("POST", "/setPresetTimer"),
            ("POST", "/resetPresetTimer"),
            ("POST", "/setVacation"),
            ("POST", "/setBoost"),
        }
    )
    assert expected == ALLOWED_REQUESTS
    assert len(ALLOWED_REQUESTS) == 12


@pytest.mark.parametrize(("method", "path"), sorted(ALLOWED_REQUESTS))
def test_every_allowed_request_passes(method: str, path: str) -> None:
    check_request(method, f"{HOST}{path}")


@pytest.mark.parametrize("path", sorted(READ_PATHS))
def test_reads_pass_on_a_read_only_client(path: str) -> None:
    check_request("GET", f"{HOST}{path}", allow_controls=False)


@pytest.mark.parametrize("path", sorted(CONTROL_PATHS))
def test_controls_are_refused_on_a_read_only_client(path: str) -> None:
    with pytest.raises(RequestRefused, match="read-only"):
        check_request("POST", f"{HOST}{path}", allow_controls=False)


@pytest.mark.parametrize("path", sorted(READ_PATHS))
def test_a_read_path_cannot_be_posted(path: str) -> None:
    with pytest.raises(RequestRefused, match="allow-list"):
        check_request("POST", f"{HOST}{path}")


@pytest.mark.parametrize("path", sorted(CONTROL_PATHS))
def test_a_control_path_cannot_be_read(path: str) -> None:
    with pytest.raises(RequestRefused, match="allow-list"):
        check_request("GET", f"{HOST}{path}")


@pytest.mark.parametrize("method", ["PUT", "DELETE", "HEAD", "OPTIONS", "PATCH", "get", "post", ""])
def test_other_methods_are_refused(method: str) -> None:
    with pytest.raises(RequestRefused, match="allow-list"):
        check_request(method, f"{HOST}/quickStatus")
    with pytest.raises(RequestRefused, match="allow-list"):
        check_request(method, f"{HOST}/setBoost")


@pytest.mark.parametrize(
    "path",
    [
        "",
        "/",
        "/notAnEndpoint",
        "/quickstatus",
        "/QUICKSTATUS",
        "/quickStatus/",
        "//quickStatus",
        "/quickStatus/../notAnEndpoint",
        "/./quickStatus",
        "/quick%53tatus",
        "/api/schedules/1",
        "/api",
        "/setBoost/extra",
        "/quickStatus;x",
    ],
)
def test_paths_off_the_list_are_refused(path: str) -> None:
    with pytest.raises(RequestRefused, match="allow-list"):
        check_request("GET", f"{HOST}{path}")
    with pytest.raises(RequestRefused, match="allow-list"):
        check_request("POST", f"{HOST}{path}")


@pytest.mark.parametrize(
    ("method", "url", "reason"),
    [
        ("GET", f"{HOST}/quickStatus?x=1", "query"),
        ("GET", f"{HOST}/quickStatus?", "query"),
        ("POST", f"{HOST}/setBoost?state=1", "query"),
        ("GET", f"{HOST}/quickStatus#a", "fragments"),
        ("GET", "https://192.168.1.50/quickStatus", "plain HTTP"),
        ("GET", "ftp://192.168.1.50/quickStatus", "plain HTTP"),
        ("GET", "//192.168.1.50/quickStatus", "plain HTTP"),
        ("GET", "/quickStatus", "plain HTTP"),
        ("GET", "http://user@192.168.1.50/quickStatus", "credentials"),
        ("GET", "http://user:pw@192.168.1.50/quickStatus", "credentials"),
        ("GET", "http://:pw@192.168.1.50/quickStatus", "credentials"),
        ("GET", "http://@192.168.1.50/quickStatus", "credentials"),
        ("GET", "http://8.8.8.8/quickStatus", "local-network"),
        ("GET", "http://192.169.1.50/quickStatus", "local-network"),
        ("GET", "http://172.32.0.1/quickStatus", "local-network"),
        ("GET", "http://172.15.0.1/quickStatus", "local-network"),
        ("GET", "http://169.253.1.1/quickStatus", "local-network"),
        ("GET", "http://0.0.0.0/quickStatus", "local-network"),
        ("GET", "http://255.255.255.255/quickStatus", "local-network"),
        ("GET", "http://example.com/quickStatus", "local-network"),
        ("GET", "http://localhost/quickStatus", "local-network"),
        ("GET", "http://192.168.001.050/quickStatus", "local-network"),
        ("GET", "http://192.168.1.050/quickStatus", "local-network"),
        ("GET", "http://010.0.0.1/quickStatus", "local-network"),
        ("GET", "http://3232235826/quickStatus", "local-network"),
        ("GET", "http://0xc0.0xa8.1.50/quickStatus", "local-network"),
        ("GET", "http://192.168.1/quickStatus", "local-network"),
        ("GET", "http://192.168.1.50./quickStatus", "local-network"),
        ("GET", "http://geyser.local./quickStatus", "local-network"),
        ("GET", "http://[::1]/quickStatus", "local-network"),
        ("GET", "http://[fe80::1]/quickStatus", "local-network"),
        ("GET", "http://[fd00::1]/quickStatus", "local-network"),
        ("GET", "http:///quickStatus", "local-network"),
        ("GET", f"{HOST}:8080/quickStatus", "port 80"),
        ("GET", f"{HOST}:443/quickStatus", "port 80"),
        ("GET", "http://10.0.0.7:8123/quickStatus", "port 80"),
        ("GET", "http://ezgeyser-70041d123456.local:8080/quickStatus", "port 80"),
        ("GET", f"{HOST}:99999/quickStatus", "valid URL"),
        ("GET", f"{HOST}:x/quickStatus", "valid URL"),
        ("GET", f"{HOST}/quick\nStatus", "valid URL"),
        ("GET", f"{HOST}/quick\tStatus", "valid URL"),
        ("GET", f"{HOST}/quickStatus\r\n", "valid URL"),
        ("GET", f" {HOST}/quickStatus", "valid URL"),
        ("GET", f"{HOST}/quick Status", "valid URL"),
        ("GET", f"{HOST}/quickStatus\x00", "valid URL"),
        ("GET", f"{HOST}/quickStatus\x7f", "valid URL"),
        ("GET", "http://\uff11\uff19\uff12.\uff11\uff16\uff18.1.50/quickStatus", "valid URL"),
        ("GET", f"{HOST}/quickStatusé", "valid URL"),
    ],
)
def test_requests_off_the_rules_are_refused(method: str, url: str, reason: str) -> None:
    with pytest.raises(RequestRefused, match=reason):
        check_request(method, url)


@pytest.mark.parametrize(
    "url",
    [
        "http://192.168.1.50:80/quickStatus",
        "http://10.0.0.7/data",
        "http://172.16.0.1/data",
        "http://172.31.255.254/data",
        "http://169.254.1.2/data",
        "http://127.0.0.1/data",
        "http://EZGEYSER-70041D123456.local/data",
        "http://ezgeyser-70041d123456.local:80/data",
    ],
)
def test_local_hosts_on_port_80_pass(url: str) -> None:
    check_request("GET", url)


@pytest.mark.parametrize("url", ["http://127.0.0.1:8080/quickStatus", "http://127.1.2.3:54321/setBoost"])
def test_loopback_hosts_may_use_any_port(url: str) -> None:
    check_request("GET" if url.endswith("quickStatus") else "POST", url)


def test_a_refusal_never_echoes_the_url() -> None:
    with pytest.raises(RequestRefused) as caught:
        check_request("GET", "http://8.8.8.8/quickStatus")
    assert "8.8.8.8" not in str(caught.value)


@pytest.mark.parametrize(
    ("text", "host"),
    [
        ("192.168.1.50", "192.168.1.50"),
        (" 10.0.0.7\n", "10.0.0.7"),
        ("172.16.0.1", "172.16.0.1"),
        ("169.254.1.2", "169.254.1.2"),
        ("127.0.0.1", "127.0.0.1"),
        ("10.0.0.0", "10.0.0.0"),
        ("EZGEYSER-70041D123456.local", "ezgeyser-70041d123456.local"),
        ("a.b.local", "a.b.local"),
    ],
)
def test_lan_host_accepts_private_ipv4_and_local_names(text: str, host: str) -> None:
    assert lan_host(text) == host


@pytest.mark.parametrize(
    "text",
    [
        "8.8.8.8",
        "1.1.1.1",
        "172.32.0.1",
        "192.168.01.1",
        "192.168.1",
        "192.168.1.256",
        "192.168.1.1.1",
        "example.com",
        "localhost",
        "local",
        ".local",
        "-geyser.local",
        "geyser-.local",
        "gey_ser.local",
        "geyser.local.",
        "geyser.localhost",
        "http://192.168.1.1",
        "192.168.1.1:80",
        "192.168.1.1/x",
        "user@192.168.1.1",
        "geyser\u212a.local",
        "\uff10.\uff10.\uff10.\uff10",
        "",
        "   ",
        "::1",
        "[::1]",
        "fe80::1",
        "a" * 250 + ".local",
    ],
)
def test_lan_host_refuses_everything_else(text: str) -> None:
    assert lan_host(text) is None


@pytest.mark.parametrize(
    ("host", "loopback"),
    [
        ("127.0.0.1", True),
        ("127.255.255.254", True),
        ("127.0.0.01", False),
        ("127.a.local", False),
        ("10.0.0.1", False),
        ("localhost", False),
        ("::1", False),
    ],
)
def test_is_loopback(host: str, loopback: bool) -> None:
    assert is_loopback(host) is loopback


@pytest.mark.parametrize(
    ("address", "local"),
    [
        ("192.168.1.50", True),
        ("10.1.2.3", True),
        ("172.20.0.1", True),
        ("169.254.0.9", True),
        ("127.0.0.1", True),
        ("::1", True),
        ("fe80::1", True),
        ("fe80::1%en0", True),
        ("febf::1", True),
        ("fc00::1", True),
        ("fd12:3456::1", True),
        ("::ffff:192.168.1.50", True),
        ("8.8.8.8", False),
        ("172.32.0.1", False),
        ("0.0.0.0", False),
        ("::", False),
        ("fec0::1", False),
        ("2001:db8::1", False),
        ("::ffff:8.8.8.8", False),
        ("geyser.local", False),
        ("", False),
    ],
)
def test_is_local_address(address: str, local: bool) -> None:
    assert is_local_address(address) is local
