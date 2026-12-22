"""拓扑场景评测的公共评分工具。

包含三部分：
  * 依赖顺序检查：pass / fail / unknown 三态，required 依赖参与自动要点全中判定
  * required_points 的拓扑维度/参数维度划分与要点匹配
  * 四维评分（拓扑理解 20%、参数正确性 25%、目标达成 40%、解释与依据 15%）
"""
from __future__ import annotations

import re
import unicodedata

WEIGHTS = {"拓扑理解": 0.20, "参数正确性": 0.25, "目标达成": 0.40, "解释与依据": 0.15}

_PARAM_PATTERNS = [
    r"\b\d{1,3}(?:\.\d{1,3}){3}\b",          # IPv4 地址/掩码
    r"\b0\.0\.0\.\d+\b",
    r"\b(?:ge|gi|gigabitethernet|serial|s|eth|vlanif|vlan-interface|loopback)\s*\d",
    r"\b\d+/\d+/\d+\b",
]
_PARAM_WORDS = (
    "ip address", "ip route", "route-static", "vlan", "router-id", "area ",
    "preference", "cost", "priority", "vrid", "dot1q", "dhcp", "dns", "nat",
    "acl", "access-list", "permit", "deny", "traffic-filter", "link-type",
    "trunk", "stp root", "no shutdown", "encapsulation", "ppp", "overload",
    "virtual-ip", "default-route", "vrrp", "端口", "接口", "掩码", "网关",
    "下一跳", "网段", "进程", "组号", "开销", "地址",
)


def norm(s: str) -> str:
    s = unicodedata.normalize("NFKC", s or "").lower()
    s = s.replace("—", "-").replace("–", "-").replace("‐", "-").replace("‑", "-")
    s = s.replace("**", "").replace("*", "").replace("`", "")
    for ch in ("“", "”", "‘", "’", '"', "'"):
        s = s.replace(ch, "")
    return re.sub(r"\s+", " ", s)


def _find_pos(text_norm: str, terms) -> tuple[int, str]:
    best, matched = -1, ""
    for t in terms or []:
        nt = norm(str(t))
        if not nt:
            continue
        pos = text_norm.find(nt)
        if pos >= 0 and (best < 0 or pos < best):
            best, matched = pos, str(t)
    return best, matched


def command_snippet(text: str) -> str:
    """提取 markdown 代码块中的配置/命令文本；若存在代码块则只在命令范围内检查顺序。"""
    pattern = "```[^" + chr(10) + "]*" + chr(10) + "(.*?)```"
    blocks = re.findall(pattern, text or "", re.S)
    if blocks:
        return chr(10).join(blocks)
    return ""


def check_dependencies(text: str, deps: list[dict]) -> list[dict]:
    """逐条检查命令依赖顺序。

    返回每条依赖的 status：
      * pass    - before/after 锚点均出现且 before 在 after 之前
      * fail    - 两锚点均出现但顺序相反（required 依赖会使自动要点全中判为未达成）
      * unknown - 回答中未能定位到 before 或 after 锚点，无法判断
    """
    cmd = command_snippet(text)
    a = norm(cmd) if cmd else norm(text)
    scope = "command_blocks" if cmd else "full_text"
    out: list[dict] = []
    for d in deps or []:
        before_terms = d.get("before_any") or [d.get("before", "")]
        after_terms = d.get("after_any") or [d.get("after", "")]
        pb, mb = _find_pos(a, before_terms)
        pa, ma = _find_pos(a, after_terms)
        if pb < 0 or pa < 0:
            status = "unknown"
        elif pb < pa:
            status = "pass"
        else:
            status = "fail"
        out.append({
            "before": d.get("before", ""),
            "after": d.get("after", ""),
            "required": bool(d.get("required", True)),
            "status": status,
            "before_pos": pb if pb >= 0 else None,
            "after_pos": pa if pa >= 0 else None,
            "matched_before": mb,
            "matched_after": ma,
            "scope": scope,
        })
    return out


def dep_summary(deps: list[dict]) -> dict:
    required = [d for d in deps if d.get("required", True)]
    return {
        "total": len(deps),
        "required": len(required),
        "pass": sum(1 for d in required if d.get("status") == "pass"),
        "fail": sum(1 for d in required if d.get("status") == "fail"),
        "unknown": sum(1 for d in required if d.get("status") == "unknown"),
    }


def point_dimension(rp: dict) -> str:
    """把 required_point 粗略归到 parameter（参数正确性）或 topology（拓扑理解）。"""
    text = " ".join([str(rp.get("point", ""))] + [str(x) for x in (rp.get("alternatives") or [])])
    tl = norm(text)
    if any(re.search(pat, tl) for pat in _PARAM_PATTERNS):
        return "parameter"
    if any(w in tl for w in _PARAM_WORDS):
        return "parameter"
    return "topology"


def match_required_points(text: str, points: list[dict]) -> tuple[list[str], list[str]]:
    hits, missing = [], []
    a = norm(text)
    for rp in points or []:
        alts = [str(x).strip() for x in rp.get("alternatives", []) if str(x).strip()]
        label = str(rp.get("point", ""))
        if not alts:
            continue
        if any(norm(x) in a for x in alts):
            hits.append(label)
        else:
            missing.append(label)
    return hits, missing


def score_four_dimensions(
    answer: str,
    item: dict,
    role: str,
    *,
    evidence_cov: float = 0.0,
    grounded_rate: float = 0.0,
    cites_valid_rate: float = 0.0,
    verification: dict | None = None,
    manual: dict | None = None,
) -> dict:
    """计算逐项四维评分与加权分。

    manual 可提供 manual_topology_0_100 / manual_parameter_0_100 /
    manual_goal_0_100 / manual_evidence_0_100 覆盖自动评分。
    verification 为该回答对应的实际结果验证记录（status: pass/partial/fail/pending）。
    """
    points = item.get("required_points") or []
    hits, missing = match_required_points(answer, points)
    hit_set = set(hits)
    topo_pts = [rp for rp in points if point_dimension(rp) == "topology"]
    param_pts = [rp for rp in points if point_dimension(rp) == "parameter"]

    def ratio(arr):
        arr = [str(rp.get("point", "")) for rp in arr]
        return (sum(1 for x in arr if x in hit_set) / len(arr)) if arr else None

    coverage = (len(hits) / len(points)) if points else 0.0
    t_val = ratio(topo_pts)
    p_val = ratio(param_pts)
    T = 100.0 * (t_val if t_val is not None else coverage)
    P = 100.0 * (p_val if p_val is not None else coverage)
    forbidden_hit = any(norm(x) in norm(answer) for x in (item.get("forbidden") or []))
    if forbidden_hit:
        P = 0.0

    deps = check_dependencies(answer, item.get("command_dependencies") or [])
    dsum = dep_summary(deps)
    auto_goal = int(bool(points) and len(hits) == len(points) and not forbidden_hit and dsum["fail"] == 0)
    G_auto = 100.0 if auto_goal else round(100.0 * coverage, 1)

    # 解释准确性（要点覆盖）+ 依据支持程度（检索要点有据、证据覆盖、引用有效）
    support = 0.0
    if role == "rag":
        support = 0.5 * (grounded_rate or 0.0) + 0.3 * (evidence_cov or 0.0) + 0.2 * (cites_valid_rate or 0.0)
    E = round(100.0 * (0.6 * coverage + 0.4 * support), 1)

    sources = {"拓扑理解": "auto_rubric", "参数正确性": "auto_rubric",
               "目标达成": "auto_proxy", "解释与依据": "auto_rubric"}
    scores = {"拓扑理解": round(T, 1), "参数正确性": round(P, 1),
              "目标达成": round(G_auto, 1), "解释与依据": E}

    if verification and verification.get("status") in ("pass", "partial", "fail"):
        scores["目标达成"] = {"pass": 100.0, "partial": 50.0, "fail": 0.0}[verification["status"]]
        sources["目标达成"] = "verified_answer"

    if manual:
        keymap = {
            "拓扑理解": "manual_topology_0_100",
            "参数正确性": "manual_parameter_0_100",
            "目标达成": "manual_goal_0_100",
            "解释与依据": "manual_evidence_0_100",
        }
        for dim, key in keymap.items():
            raw = str(manual.get(key, "") or "").strip()
            if raw:
                try:
                    scores[dim] = float(raw)
                    sources[dim] = "manual"
                except ValueError:
                    pass

    weighted = round(
        WEIGHTS["拓扑理解"] * scores["拓扑理解"]
        + WEIGHTS["参数正确性"] * scores["参数正确性"]
        + WEIGHTS["目标达成"] * scores["目标达成"]
        + WEIGHTS["解释与依据"] * scores["解释与依据"],
        1,
    )
    required_total = len(points) + dsum["required"]
    necessary_ok = len(hits) + dsum["pass"]
    necessary_rate = round(necessary_ok / required_total, 3) if required_total else 0.0

    return {
        "hits": hits,
        "missing": missing,
        "point_coverage": round(coverage, 3),
        "auto_goal": auto_goal,
        "forbidden_hit": forbidden_hit,
        "dependencies": deps,
        "dep_summary": dsum,
        "necessary_constraint_rate": necessary_rate,
        "dimensions": scores,
        "dimension_sources": sources,
        "weighted_score": weighted,
        "weighted_formula": "0.20*T + 0.25*P + 0.40*G + 0.15*E",
    }
