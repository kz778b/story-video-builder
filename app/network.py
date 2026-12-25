"""LAN URL helpers for using Thalika Studio from a phone on the same Wi-Fi."""
from __future__ import annotations

import socket

DEFAULT_PORT = 8000
FIREWALL_HELP_MY = (
    "Windows Firewall က Allow access မေးရင် Private networks ကို အမှန်ခြံပေးပြီး "
    "Allow access နှိပ်ပါ။ မမေးခဲ့ရင် Windows Security → Firewall & network protection → "
    "Allow an app through firewall မှာ Python ကို Private/Public ခွင့်ပြုပါ။ "
    "ဖုန်းနဲ့ PC ဟာ Wi-Fi တစ်ခုတည်းမှာ ရှိရပါမယ်။"
)


def lan_ip() -> str:
    """Best local IPv4 address reachable by devices on the same LAN."""
    try:
        host_ip = socket.gethostbyname(socket.gethostname())
        if host_ip and not host_ip.startswith("127."):
            return host_ip
    except OSError:
        pass
    sock = None
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.settimeout(0.2)
        # UDP connect does not send packets; it only selects the outbound interface.
        sock.connect(("8.8.8.8", 80))
        ip = sock.getsockname()[0]
        if ip and not ip.startswith("127."):
            return ip
    except OSError:
        pass
    finally:
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass
    return "127.0.0.1"


def server_info(port: int = DEFAULT_PORT) -> dict:
    ip = lan_ip()
    return {
        "host": "0.0.0.0",
        "port": port,
        "lan_ip": ip,
        "lan_url": f"http://{ip}:{port}",
        "local_url": f"http://127.0.0.1:{port}",
        "firewall_help_my": FIREWALL_HELP_MY,
    }
