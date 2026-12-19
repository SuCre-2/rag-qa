"""语料覆盖度体检：按知识点统计三厂商命令在知识库里的覆盖情况。

用法：python scripts/coverage_check.py
输出：每个知识点 × 厂商的命中片段数，以及该知识点的代表性命令是否出现。
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.config import load_config  # noqa: E402
from app.stores import BM25Store    # noqa: E402

# 知识点 → 各厂商代表性命令/术语（命中即算该厂商覆盖此点）
TOPICS: dict[str, dict[str, list[str]]] = {
    "设备视图/CLI": {"huawei": ["system-view"], "h3c": ["system-view"], "cisco": ["configure terminal"]},
    "IP 编址/子网": {"huawei": ["ip address"], "h3c": ["ip address"], "cisco": ["ip address"]},
    "以太网接口": {"huawei": ["interface gigabitethernet"], "h3c": ["interface gigabitethernet"], "cisco": ["interface gigabitethernet"]},
    "VLAN 创建": {"huawei": ["vlan batch", "vlan 10"], "h3c": ["vlan 10"], "cisco": ["vlan 10"]},
    "Access 口划 VLAN": {"huawei": ["port default vlan"], "h3c": ["port access vlan"], "cisco": ["switchport access vlan"]},
    "Trunk 配置": {"huawei": ["port link-type trunk", "port trunk allow-pass"], "h3c": ["port link-type trunk"], "cisco": ["switchport mode trunk"]},
    "Hybrid 口": {"huawei": ["port link-type hybrid"], "h3c": ["port link-type hybrid"], "cisco": []},
    "STP/RSTP": {"huawei": ["stp mode", "stp root"], "h3c": ["stp mode", "stp edged-port"], "cisco": ["spanning-tree", "portfast"]},
    "链路聚合": {"huawei": ["eth-trunk"], "h3c": ["link-aggregation"], "cisco": ["channel-group", "port-channel"]},
    "静态路由": {"huawei": ["ip route-static"], "h3c": ["ip route-static"], "cisco": ["ip route"]},
    "OSPF": {"huawei": ["ospf 1", "area 0"], "h3c": ["ospf 1", "area 0"], "cisco": ["router ospf"]},
    "OSPFv3/IPv6 路由": {"huawei": ["ospfv3"], "h3c": ["ospfv3"], "cisco": ["ipv6 ospf", "ospfv3"]},
    "BGP": {"huawei": ["bgp "], "h3c": ["bgp "], "cisco": ["router bgp"]},
    "IS-IS": {"huawei": ["isis "], "h3c": ["isis "], "cisco": ["router isis"]},
    "NAT": {"huawei": ["nat outbound", "nat server"], "h3c": ["nat outbound", "nat server"], "cisco": ["ip nat inside source"]},
    "DHCP": {"huawei": ["ip pool", "dhcp select"], "h3c": ["dhcp server ip-pool", "dhcp select"], "cisco": ["ip dhcp pool"]},
    "ACL": {"huawei": ["acl number", "traffic-filter"], "h3c": ["acl number", "packet-filter"], "cisco": ["access-list", "ip access-group"]},
    "端口安全": {"huawei": ["port-security enable"], "h3c": ["port-security enable"], "cisco": ["switchport port-security"]},
    "DHCP Snooping/DAI": {"huawei": ["dhcp snooping", "arp anti-attack"], "h3c": ["dhcp snooping", "arp detection"], "cisco": ["ip dhcp snooping", "ip arp inspection"]},
    "802.1X 认证": {"huawei": ["dot1x enable", "802.1x"], "h3c": ["dot1x"], "cisco": ["dot1x", "authentication port-control"]},
    "VRRP": {"huawei": ["vrrp vrid"], "h3c": ["vrrp vrid"], "cisco": ["vrrp"]},
    "设备管理/SNMP": {"huawei": ["snmp-agent"], "h3c": ["snmp-agent"], "cisco": ["snmp-server"]},
    "NTP/Syslog": {"huawei": ["ntp-service", "info-center"], "h3c": ["ntp-service", "info-center"], "cisco": ["ntp server", "logging host"]},
    "SSH/Telnet": {"huawei": ["stelnet server enable"], "h3c": ["ssh server enable"], "cisco": ["crypto key generate rsa", "transport input ssh"]},
    "WLAN/无线": {"huawei": ["wlan", "ssid"], "h3c": ["wlan", "ssid"], "cisco": ["wlan", "capwap"]},
    "QoS": {"huawei": ["traffic behavior", "qos"], "h3c": ["qos", "traffic behavior"], "cisco": ["class-map", "policy-map"]},
    "组播": {"huawei": ["igmp", "pim"], "h3c": ["igmp", "pim"], "cisco": ["ip igmp", "ip pim"]},
    "MPLS": {"huawei": ["mpls", "ldp"], "h3c": ["mpls", "ldp"], "cisco": ["mpls", "ldp"]},
    "VXLAN": {"huawei": ["vxlan", "vni"], "h3c": ["vxlan"], "cisco": ["vxlan"]},
    "IPsec VPN": {"huawei": ["ipsec"], "h3c": ["ipsec"], "cisco": ["crypto ipsec", "ipsec"]},
    "堆叠/IRF": {"huawei": ["stack"], "h3c": ["irf"], "cisco": ["stackwise", "stack"]},
    "端口镜像": {"huawei": ["port-mirroring", "observe-port"], "h3c": ["mirroring-group"], "cisco": ["monitor session"]},
    "BFD": {"huawei": ["bfd"], "h3c": ["bfd"], "cisco": ["bfd"]},
    "路由策略": {"huawei": ["route-policy"], "h3c": ["route-policy"], "cisco": ["route-map"]},
    "策略路由": {"huawei": ["policy-based-route"], "h3c": ["policy-based-route"], "cisco": ["route-map", "policy routing"]},
    "网络自动化/SDN": {"huawei": ["netconf", "restconf"], "h3c": ["netconf"], "cisco": ["netconf", "restconf", "yang"]},
}


def main():
    cfg = load_config()
    store = BM25Store(cfg)
    texts = [re.sub(r"\s+", " ", t).lower() for t in store.texts]
    metas = store.metas
    total = {v: sum(1 for m in metas if m.get("vendor") == v) for v in ("huawei", "h3c", "cisco")}

    print(f"库内片段：华为 {total['huawei']} / H3C {total['h3c']} / Cisco {total['cisco']}\n")
    header = f"{'知识点':<18}{'华为':>8}{'H3C':>8}{'Cisco':>8}   缺失厂商"
    print(header)
    print("-" * len(header))
    gaps = []
    for topic, by_vendor in TOPICS.items():
        row = {}
        for vendor, kws in by_vendor.items():
            if not kws:
                row[vendor] = -1
                continue
            cnt = 0
            for t, m in zip(texts, metas):
                if m.get("vendor") != vendor:
                    continue
                if any(k.lower() in t for k in kws):
                    cnt += 1
            row[vendor] = cnt
        missing = [v for v in ("huawei", "h3c", "cisco")
                   if row.get(v, 0) <= 0]
        if missing:
            gaps.append((topic, missing))
        def fmt(v):
            return "—" if v < 0 else str(v)
        print(f"{topic:<18}{fmt(row['huawei']):>8}{fmt(row['h3c']):>8}{fmt(row['cisco']):>8}   "
              + ("、".join(missing) if missing else ""))

    print("\n结论：")
    if not gaps:
        print("  三厂商均有覆盖")
    for t, ms in gaps:
        print(f"  {t}：缺 {'、'.join(ms)}")


if __name__ == "__main__":
    main()
