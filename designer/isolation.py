"""Start-up check of the designer container: is it really shut in? Checked by behaviour, not by version numbers.

It must have no route out, neither a public address nor the Docker host may answer, and the only things it can reach
are the Clad server and the egress proxy. Docker Engine 28 or newer with `gateway_mode_ipv4: isolated` on an internal
network does that; an older engine that ignores the option leaves the host on the network, which this finds.
"""
import concurrent.futures
import errno
import ipaddress
import os
import socket
import time

TIMEOUT = 3
PUBLIC = [("1.1.1.1", 443), ("8.8.8.8", 53), ("api.anthropic.com", 443), ("2606:4700:4700::1111", 443)]
HOST_PORTS = (22, 80, 443, 2375, 2376, 3128, 8801, 9443)
CLAD, PROXY = ("clad", 8801), ("egress-proxy", 3128)
FIX = ("The designer is not isolated and will not start. It needs Docker Engine 28 or newer and the compose network "
       "with `internal: true` and `com.docker.network.bridge.gateway_mode_ipv4: isolated` (README, Claude in Docker).")


def reach(host, port):
    """True when something answered: connected, or refused/reset (the machine is there). Uses no proxy."""
    try:
        socket.create_connection((host, port), TIMEOUT).close()
        return True
    except OSError as e:
        return e.errno in (errno.ECONNREFUSED, errno.ECONNRESET)


def parse_routes(text):
    """/proc/net/route -> (default gateways, directly connected IPv4 networks)."""
    gateways, networks = [], []

    def ip(h):
        return ipaddress.IPv4Address(bytes.fromhex(h)[::-1])
    for line in text.splitlines()[1:]:
        f = line.split()
        if len(f) < 8 or f[0] == "lo":
            continue
        dest, gw, mask = ip(f[1]), ip(f[2]), ip(f[7])
        if int(mask) == 0:
            gateways.append(str(gw))
        elif int(gw) == 0:
            networks.append(ipaddress.IPv4Network(f"{dest}/{mask}", strict=False))
    return gateways, networks


def addresses(host, port):
    try:
        return {i[4][0] for i in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)}
    except OSError:
        return set()


def own_address(peer):
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect((peer, 9))
            return s.getsockname()[0]
    except OSError:
        return None


def proxy_refuses(host, port):
    """Our proxy answers 403 to a host that is not on its list."""
    try:
        with socket.create_connection((host, port), TIMEOUT) as s:
            s.sendall(b"CONNECT example.com:443 HTTP/1.1\r\n\r\n")
            return s.recv(64).startswith(b"HTTP/1.1 403")
    except OSError:
        return False


def sleep_a_bit():
    time.sleep(2)
    return False


def problems(routes, reach=reach, addresses=addresses, own=own_address, refuses=proxy_refuses):
    """Every way out found, as texts; [] when the container is shut in. Clad and the proxy must answer already."""
    out = []
    gateways, networks = parse_routes(routes)
    out += [f"there is a default route via {g}" for g in gateways]
    known = addresses(*CLAD) | addresses(*PROXY)
    known |= {own(a) for a in list(known)[:1]}
    hosts = set(gateways) | {str(n.network_address + 1) for n in networks}
    targets = list(PUBLIC) + [(h, p) for h in sorted(hosts - known) for p in HOST_PORTS]
    with concurrent.futures.ThreadPoolExecutor(max_workers=16) as pool:
        for (host, port), answered in zip(targets, pool.map(lambda t: reach(*t), targets)):
            if answered:
                out.append(f"{host}:{port} answers")
    if not any(refuses(*PROXY) or sleep_a_bit() for _ in range(5)):   # the proxy may still be starting
        out.append(f"{PROXY[0]}:{PROXY[1]} is not the egress proxy (a host outside its list was not refused)")
    return out


def wait_for_services(reach=reach, seconds=180, sleep=time.sleep):
    """Clad and the proxy need a moment after `up`. -> the ones still not answering."""
    end = time.monotonic() + seconds
    while True:
        missing = [f"{h}:{p}" for h, p in (CLAD, PROXY) if not reach(h, p)]
        if not missing or time.monotonic() >= end:
            return missing
        sleep(3)


def check(marker, log=print):
    """Writes `marker` and returns True when isolated. The dispatcher starts no session without it."""
    try:
        os.unlink(marker)
    except FileNotFoundError:
        pass
    missing = wait_for_services()
    if missing:
        log(f"isolation check: {', '.join(missing)} does not answer. Is the clad stack running?")
        return False
    try:
        with open("/proc/net/route") as f:
            found = problems(f.read())
    except OSError as e:
        found = [f"the routes cannot be read ({e})"]
    if found:
        for p in found[:12]:
            log(f"isolation check FAILED: {p}")
        log(FIX)
        return False
    with open(marker, "w") as f:
        f.write("ok\n")
    log("isolation check passed: only the Clad server and the egress proxy are reachable")
    return True
