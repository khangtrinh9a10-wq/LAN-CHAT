"""Đọc IPv4 và subnet của card LAN đang kết nối trên Windows."""

from ipaddress import IPv4Interface
import json
import subprocess
import sys


def detect_lan_interface() -> IPv4Interface:
    """Chọn card vật lý đang kết nối, ưu tiên có gateway rồi metric nhỏ."""
    if sys.platform != "win32":
        raise OSError("Tự nhận mạng hiện hỗ trợ Windows; hãy truyền --broadcast <IPv4>")
    script = """
    $ErrorActionPreference = 'Stop'
    $items = @(Get-NetIPConfiguration -Detailed | ForEach-Object {
        $config = $_
        foreach ($address in $config.IPv4Address) {
            if ($address.AddressState -eq 4 -and -not $address.SkipAsSource) {
                [pscustomobject]@{
                    ip = $address.IPAddress
                    prefix = [int]$address.PrefixLength
                    gateway = [bool]$config.IPv4DefaultGateway
                    metric = [int]$config.NetIPv4Interface.InterfaceMetric
                }
            }
        }
    })
    ConvertTo-Json -InputObject $items -Compress
    """
    try:
        result = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True, text=True, timeout=30, check=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        candidates = []
        for item in json.loads(result.stdout):
            interface = IPv4Interface(f"{item['ip']}/{item['prefix']}")
            if (interface.network.prefixlen < 31 and not interface.ip.is_loopback
                    and not interface.ip.is_unspecified and not interface.ip.is_multicast
                    and interface.ip not in (interface.network.network_address,
                                             interface.network.broadcast_address)):
                candidates.append((not item["gateway"], item["metric"], int(interface.ip), interface))
        if candidates:
            return min(candidates)[-1]
    except (OSError, subprocess.SubprocessError, ValueError, TypeError, KeyError) as exc:
        raise OSError("Không đọc được cấu hình LAN. Dùng --broadcast <IPv4> để chọn thủ công.") from exc
    raise OSError("Không tìm thấy card LAN IPv4 đang kết nối. Kiểm tra Wi-Fi/Ethernet hoặc dùng --broadcast <IPv4>.")
