"""从哪些地址能打开：这台电脑自己和 Tailscale。局域网和公网地址从不监听。"""
import ipaddress

LOCAL, TAILSCALE = '这台电脑', 'Tailscale'
_TAILNET = ipaddress.ip_network('100.64.0.0/10')


def kind_of(text):
    try:
        address = ipaddress.ip_address(text)
    except ValueError:
        return ''
    address = address if address.version == 4 else address.ipv4_mapped
    if address is None:
        return ''
    return LOCAL if address.is_loopback else TAILSCALE if address in _TAILNET else ''


def allowed(own, client):
    """只回答同一范围里的设备：从 Tailscale 地址进来的，对方也得是 Tailscale 里的。"""
    kind = kind_of(own)
    return bool(kind) and kind_of(client) == kind


def find(adapters=None):
    """[(哪一种, 地址)]。按网卡名再核对一次 Tailscale：有的运营商也给用户发这一段地址。"""
    return [(LOCAL, '127.0.0.1'), *((TAILSCALE, address) for name, address in (_adapters() if adapters is None else adapters)
                                    if kind_of(address) == TAILSCALE and 'tailscale' in name.casefold())]


def _adapters():
    import psutil
    up = {name for name, stats in psutil.net_if_stats().items() if stats.isup}
    return [(name, one.address) for name, addresses in psutil.net_if_addrs().items() if name in up
            for one in addresses if '.' in one.address]
