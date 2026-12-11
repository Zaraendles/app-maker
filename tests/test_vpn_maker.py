#!/usr/bin/env python3
"""Tests for VPN Maker + proxy checker, using local mock servers only.
Run: python3 tests/test_vpn_maker.py"""
import json
import socket
import sys
import tempfile
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import vpn_maker as vm

PASS = FAIL = 0


def check(name, cond):
    global PASS, FAIL
    if cond:
        PASS += 1; print(f"  ok  {name}")
    else:
        FAIL += 1; print(f"FAIL  {name}")


def serve_once(handler):
    """Start a one-shot local TCP server; return its port."""
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(5)
    port = srv.getsockname()[1]

    def run():
        try:
            while True:
                conn, _ = srv.accept()
                threading.Thread(target=handler, args=(conn,), daemon=True).start()
        except OSError:
            pass

    threading.Thread(target=run, daemon=True).start()
    return port, srv


def socks5_ok(conn):
    with conn:
        data = conn.recv(10)
        if data and data[0] == 5:
            conn.sendall(b"\x05\x00")  # no-auth accepted


def socks5_auth(conn):
    with conn:
        conn.recv(10)
        conn.sendall(b"\x05\x02")  # ask user/pass
        data = conn.recv(100)
        conn.sendall(b"\x01\x00")  # auth ok


def http_ok(conn):
    with conn:
        conn.recv(1024)
        conn.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")


def garbage(conn):
    with conn:
        conn.recv(100)
        conn.sendall(b"hello, not a proxy")


socks_port, s1 = serve_once(socks5_ok)
auth_port, s2 = serve_once(socks5_auth)
http_port, s3 = serve_once(http_ok)
garbage_port, s4 = serve_once(garbage)
# A dead port: bind then close so nothing listens there.
tmp_sock = socket.socket(); tmp_sock.bind(("127.0.0.1", 0))
dead_port = tmp_sock.getsockname()[1]; tmp_sock.close()

# --- Parsing ---
p = vm.parse_proxy("socks5://1.2.3.4:1080")
check("parse socks5", p["host"] == "1.2.3.4" and p["port"] == 1080 and p["scheme"] == "socks5")
p = vm.parse_proxy("http://user:pass@proxy.example.com:8080")
check("parse http with auth", p["username"] == "user" and p["password"] == "pass")
p = vm.parse_proxy("5.6.7.8:3128")
check("parse bare host:port defaults socks5", p["scheme"] == "socks5")
check("parse rejects junk", vm.parse_proxy("not a proxy") is None)
check("parse rejects bad port", vm.parse_proxy("1.2.3.4:99999") is None)
lst = vm.parse_proxy_list("socks5://1.1.1.1:1080\n# comment\nsocks5://1.1.1.1:1080, http://2.2.2.2:8080\n")
check("list parse + dedupe", len(lst) == 2)

# --- Checking against local mocks ---
r = vm.check_proxy(vm.parse_proxy(f"socks5://127.0.0.1:{socks_port}"), timeout=3)
check("socks5 alive", r["alive"] and r["latency_ms"] is not None)
r = vm.check_proxy(vm.parse_proxy(f"socks5://user:pass@127.0.0.1:{auth_port}"), timeout=3)
check("socks5 auth alive", r["alive"])
r = vm.check_proxy(vm.parse_proxy(f"http://127.0.0.1:{http_port}"), timeout=3,
                   target_host="127.0.0.1", target_port=80)
check("http proxy alive", r["alive"])
r = vm.check_proxy(vm.parse_proxy(f"socks5://127.0.0.1:{garbage_port}"), timeout=3)
check("garbage server marked dead", not r["alive"])
r = vm.check_proxy(vm.parse_proxy(f"socks5://127.0.0.1:{dead_port}"), timeout=3)
check("dead port marked dead", not r["alive"] and r["error"])

report = vm.check_proxies([
    vm.parse_proxy(f"socks5://127.0.0.1:{dead_port}"),
    vm.parse_proxy(f"socks5://127.0.0.1:{socks_port}"),
    vm.parse_proxy(f"http://127.0.0.1:{http_port}"),
], timeout=3, target_host="127.0.0.1")
check("dead cut from working list", len(report["working"]) == 2 and len(report["dead"]) == 1)
check("working ranked by latency",
      report["working"][0]["latency_ms"] <= report["working"][1]["latency_ms"])

# --- Export ---
with tempfile.TemporaryDirectory() as tmp:
    tmp = Path(tmp)
    vm.export_working(report["working"], tmp / "working.json")
    data = json.loads((tmp / "working.json").read_text())
    check("export json for app", len(data) == 2 and "host" in data[0])
    vm.export_working(report["working"], tmp / "working.txt")
    check("export txt lines", len((tmp / "working.txt").read_text().strip().splitlines()) == 2)

    # --- VPN project generation ---
    out = tmp / "my-vpn"
    info = vm.generate_vpn_project(out, "My VPN", "com.example.myvpn", report["working"])
    check("vpn mode recorded", info["mode"] == "vpn" and info["proxies_included"] == 2)
    manifest = (out / "app/src/main/AndroidManifest.xml").read_text()
    check("manifest has VpnService", "BIND_VPN_SERVICE" in manifest and "MyVpnService" in manifest)
    svc = (out / "app/src/main/java/com/example/myvpn/MyVpnService.java").read_text()
    check("service builds tunnel", "addRoute" in svc and "establish()" in svc)
    check("tun2socks spot marked honestly", "tun2socks plugs in here" in svc)
    act = (out / "app/src/main/java/com/example/myvpn/MainActivity.java").read_text()
    check("activity asks VPN permission", "VpnService.prepare" in act)
    check("activity reads proxies.json", "proxies.json" in act)
    baked = json.loads((out / "app/src/main/assets/proxies.json").read_text())
    check("working proxies baked in", len(baked) == 2)
    readme = (out / "README.md").read_text()
    check("readme honest about proxy privacy", "not a reputable VPN" in readme)
    check("readme honest about tun2socks", "tun2socks" in readme)
    check("no hidden server claim in code", "hidden" in svc.lower())

    # Empty proxy list still generates, with empty assets file
    out2 = tmp / "empty-vpn"
    vm.generate_vpn_project(out2, "Empty VPN", "com.example.emptyvpn", [])
    check("empty proxies ok",
          json.loads((out2 / "app/src/main/assets/proxies.json").read_text()) == [])

    try:
        vm.generate_vpn_project(tmp / "bad", "Bad", "Bad Package!", [])
        check("rejects bad package", False)
    except ValueError:
        check("rejects bad package", True)

for s in (s1, s2, s3, s4):
    s.close()

print(f"\n{PASS} passed, {FAIL} failed")
sys.exit(1 if FAIL else 0)
