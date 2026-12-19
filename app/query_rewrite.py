"""查询改写：把中文提问里的术语映射成英文命令词，供 BM25 使用。

背景：语料里 Cisco 官方手册是英文，用户提问是中文。BM25 是字面匹配，
不做这一层，问"怎么配 Trunk"时英文命令块几乎不可能被召回。
这里用规则词典而不是大模型，零额外延迟、可解释、便于写进论文。
"""
from __future__ import annotations

import re

# 中文术语 / 简称 → 英文检索词（多厂商写法都给）
TERM_MAP: dict[str, list[str]] = {
    "生成树": ["spanning-tree", "stp", "mst"],
    "链路聚合": ["eth-trunk", "channel-group", "link-aggregation", "port-channel"],
    "端口安全": ["port-security", "max-mac-count", "port-security enable"],
    "访问控制": ["acl", "access-list", "access-group", "packet-filter"],
    "地址转换": ["nat", "ip nat"],
    "静态路由": ["ip route", "ip route-static"],
    "默认路由": ["0.0.0.0", "default route", "ip route-static 0.0.0.0"],
    "直连路由": ["direct", "connected"],
    "路由表": ["routing table", "ip route", "display ip routing-table"],
    "单臂路由": ["subinterface", "encapsulation dot1q", "dot1q termination"],
    "三层交换": ["interface vlan", "ip routing", "vlanif"],
    "虚拟局域网": ["vlan"],
    "地址池": ["ip pool", "dhcp pool"],
    "端口镜像": ["monitor session", "port-mirroring", "mirroring-group", "observe-port"],
    "镜像": ["mirroring-group", "monitor session", "observe-port", "port-mirroring"],
    "堆叠": ["stack", "irf", "stackwise"],
    "虚拟路由冗余": ["vrrp", "vrid"],
    "认证": ["authentication", "dot1x", "802.1x"],
    "无线": ["wlan", "ssid", "capwap", "vap"],
    "组播": ["igmp", "pim", "multicast"],
    "流量策略": ["traffic behavior", "qos", "policy-map", "class-map"],
    "路由策略": ["route-policy", "route-map"],
    "策略路由": ["policy-based-route", "pbr"],
    "网络地址转换": ["nat"],
    "动态主机配置": ["dhcp"],
    "域名解析": ["dns"],
    "时间同步": ["ntp"],
    "日志": ["syslog", "info-center", "logging"],
    "网管": ["snmp"],
    "安全外壳": ["ssh", "stelnet"],
    "链路聚合组": ["eth-trunk", "channel-group"],
}

# 动词 → 命令关键词
ACTION_MAP: dict[str, list[str]] = {
    "配置": ["configure", "config"],
    "查看": ["show", "display"],
    "删除": ["undo", "no "],
    "启用": ["enable", "undo shutdown"],
    "关闭": ["shutdown", "disable"],
    "允许": ["allowed", "allow-pass", "permit"],
    "拒绝": ["deny"],
    "划入": ["access vlan", "default vlan"],
    "加入": ["add", "allow-pass", "join"],
}

# 常见协议/术语缩写，原样保留并补小写形式
KEEP_TERMS = re.compile(
    r"\b(?:vlan|trunk|access|hybrid|stp|rstp|mstp|ospf|ospfv3|bgp|isis|rip|eigrp|"
    r"acl|nat|pat|dhcp|dns|ntp|snmp|ssh|telnet|vrrp|bfd|qos|mpls|vxlan|ipsec|"
    r"wlan|ssid|ap|ac|poe|stp|lacp|irf|stack)\b", re.I)


# 跨厂商对比题：同一知识点在各厂商手册里的写法不同，按厂商补充自己的命令词
VENDOR_TERMS: dict[str, dict[str, list[str]]] = {
    "trunk": {"cisco": ["switchport mode trunk", "switchport trunk allowed vlan"],
              "huawei": ["port link-type trunk", "port trunk allow-pass vlan"],
              "h3c": ["port link-type trunk", "port trunk permit vlan"]},
    "vlan": {"cisco": ["vlan 10", "switchport access vlan"],
             "huawei": ["vlan batch", "port default vlan"],
             "h3c": ["vlan 10", "port access vlan"]},
    "静态路由": {"cisco": ["ip route"], "huawei": ["ip route-static"], "h3c": ["ip route-static"]},
    "ospf": {"cisco": ["router ospf", "network area"], "huawei": ["ospf 1", "area 0"],
             "h3c": ["ospf 1", "area 0"]},
    "acl": {"cisco": ["access-list", "ip access-group"], "huawei": ["acl number", "traffic-filter"],
            "h3c": ["acl number", "packet-filter"]},
    "nat": {"cisco": ["ip nat inside source"], "huawei": ["nat outbound"], "h3c": ["nat outbound"]},
    "端口安全": {"cisco": ["switchport port-security maximum"],
                 "huawei": ["port-security enable", "max-mac-count"],
                 "h3c": ["port-security enable", "port-security max-mac-count"]},
    "镜像": {"cisco": ["monitor session"], "huawei": ["observe-port", "port-mirroring"],
             "h3c": ["mirroring-group"]},
    "stp": {"cisco": ["spanning-tree portfast"], "huawei": ["stp edged-port"], "h3c": ["stp edged-port"]},
    "链路聚合": {"cisco": ["channel-group"], "huawei": ["eth-trunk"], "h3c": ["link-aggregation"]},
    "vrrp": {"cisco": ["vrrp 1 ip"], "huawei": ["vrrp vrid"], "h3c": ["vrrp vrid"]},
}


def expand_for_vendor(query: str, vendor: str) -> str:
    """按厂商补齐该厂商的专用命令写法，用于跨厂商对比检索。"""
    low = query.lower()
    extra: list[str] = []
    for topic, per_vendor in VENDOR_TERMS.items():
        key = topic.lower()
        if key in low or key in query:
            extra.extend(per_vendor.get(vendor, []))
    return (query + " " + " ".join(extra)) if extra else query



# 组合规则：中文"动词 + 名词"直接拼出英文命令短语
_NOUN_EN = {
    "vlan": ["vlan"], "ospf": ["ospf"], "stp": ["spanning-tree", "stp"],
    "生成树": ["spanning-tree", "stp"], "路由": ["route"], "接口": ["interface"],
    "邻居": ["neighbor", "peer"], "端口": ["interface", "port"], "nat": ["nat"],
    "acl": ["acl"], "dhcp": ["dhcp"], "vrrp": ["vrrp"], "镜像": ["monitor session"],
}
_VIEW_WORDS = ("查看", "显示", "查询", "看")


def _compose(query: str) -> list[str]:
    """按"查看/划入/跳过/重载"等动词组合出命令短语。"""
    low = query.lower()
    out: list[str] = []
    nouns = [en for zh, en in _NOUN_EN.items() if zh in low]
    if any(w in query for w in _VIEW_WORDS):
        for ens in nouns:
            for en in ens:
                out += [f"show {en}", f"display {en}"]
        if "邻居" in query:
            out += ["show ip ospf neighbor", "display ospf peer"]
    if any(w in query for w in ("划入", "加入", "划分到")) and "vlan" in low:
        out += ["switchport access vlan", "port access vlan", "port default vlan"]
    if any(w in query for w in ("跳过", "边缘", "收敛")) and ("stp" in low or "生成树" in query):
        out += ["spanning-tree portfast", "stp edged-port"]
    if any(w in query for w in ("重载", "复用", "端口转换", "pat",
                                "上网", "访问互联网", "访问外网", "共享上网")):
        out += ["ip nat inside source overload", "nat outbound", "easy-ip", "pat"]
    if "dhcp" in low and any(w in query for w in ("服务器", "地址池")):
        out += ["ip dhcp pool", "dhcp server ip-pool", "ip pool"]
    if "ssh" in low:
        out += ["crypto key generate rsa", "stelnet server enable", "ssh server enable"]
    return out

def expand_query(query: str) -> str:
    """返回"原问题 + 英文检索词"，专供 BM25。"""
    extra: list[str] = []
    for zh, ens in TERM_MAP.items():
        if zh in query:
            extra.extend(ens)
    for zh, ens in ACTION_MAP.items():
        if zh in query:
            extra.extend(ens)
    for m in KEEP_TERMS.findall(query):
        extra.append(m.lower())
    # 英文短语原样保留（用户可能直接写命令）
    extra.extend(re.findall(r"[A-Za-z][\w\-\.]*(?:\s+[A-Za-z][\w\-\.]*){1,3}", query))
    extra.extend(_compose(query))

    if not extra:
        return query
    # 去重且保序
    seen, uniq = set(), []
    for e in extra:
        e = e.strip().lower()
        if e and e not in seen:
            seen.add(e)
            uniq.append(e)
    return query + " " + " ".join(uniq)
