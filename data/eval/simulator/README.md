# 拓扑场景模拟器验证说明

## 目录
- `ensp/T01.topo` ... `T12.topo`（7 个华为/Huawei 拓扑）：由 `EnspTopo`（MIT）生成，可在华为 eNSP 中打开；设备接口与控制台端口已写入 `.topo`。
- `topology_verify_plan.csv`：12 个拓扑对应的模拟器/验证方式与当前状态。

## 当前环境核对（2026-12-21）
- 华为 eNSP：已安装（`C:\Program Files\Huawei\eNSP\eNSP_Client.exe`），已为 T01/T02/T04/T05/T06/T08/T12 生成 `.topo`。
- Cisco Packet Tracer 6.2：仅在 `C:\Users\SuCre\Cisco Packet Tracer 6.2sv` 发现用户数据残留，未找到可执行主程序（原注册表安装目录不存在），Cisco 拓扑（T07/T10/T11）暂标记为人工评审/待安装模拟器后验证。
- H3C：`C:\Program Files\HCL` 为空，未发现 HCL 可执行程序；H3C 拓扑（T03/T09）按人工评审处理。

## 验证流程（人工/模拟器）
1. 打开对应 `.topo`，启动设备并等待接口 up。
2. 在 `data/eval/topology_scenarios.json` 中取 `TOP-Txx-04`（多条件综合判断）的 `gold_answer` 命令脚本，按设备粘贴到 CLI。
3. 按 `required_points` 逐条核对（设备/接口/地址/命令/依赖顺序）。
4. 在 `data/eval/results/topology_manual_review.csv` 中记录 `manual_*` 各维度分（0–100）、`manual_goal_passed`、评审人和备注。
5. 加权分：`S = 0.20*拓扑理解 + 0.25*参数正确性 + 0.40*目标达成 + 0.15*解释与依据`；目标未通过时标记“目标未达成”，加权分只作辅助。

> 未实际在设备/模拟器执行的目标，不写成“实验验证生效”；按“人工评审通过 / 待模拟器验证”如实记录。

## EVE-NG 实测（2026-12-21）
- 虚拟机：`D:\Virtual Machines\EVE\EVE.vmx`，IP `192.168.153.130`，Web `http://192.168.153.130`（admin/eve），EVE-NG 2.0.3-105；`/dev/kvm` 可用。
- 已验证 **T11（企业总部—分支 OSPF）**：实验 `RAG_VERIFY_T11`（归档 `eve/RAG_VERIFY_T11.unl`）
  - 节点：R1/R2 `vios`，SW1/SW2 `viosl2`，PC1/PC2/SRV `vpcs`；
  - 配置结果：R1↔R2 OSPF 邻居 `FULL`，R1 学到 `O 192.168.20.0/24 via 10.0.0.2`；PC1 ping PC2 与 PC2 ping PC1 均为 84 bytes 回包；R1 ping PC2 `!!! 3/3`；
  - 证据：`eve_verify_T11.json`；`topology_manual_review.csv` 的 `TOP-T11-04` 已填 `manual_goal_passed=是`；
  - 平台差异：vIOS 无 Serial 接口，WAN 用 `Gi0/1` + `ip ospf network point-to-point` 替代题目中的 `S0/0/0`；交换机用 Cisco `viosl2`，命令语义等价。
- 其余可用镜像：`c3725`/`c7200`/`iol`/`asa`/`asav`、`huaweiar1k`、`h3cvsr2k`、`vpcs`。华为 AR1000v 控制台为 VNC、H3C vSR2000 为路由器（不能替代 H3C 二层交换机），相关拓扑仍需 eNSP/人工评审或后续适配。

## EVE-NG 实测 T07（2026-12-21）
- 实验 `RAG_VERIFY_T07`（归档 `eve/RAG_VERIFY_T07.unl`）：R1/R2/ISP/R3 为 Cisco `vios`，PC11/PC21/SRV 为 `vpcs`；证据 `eve_verify_T07.json`。
- 实测结果：R1 配置 NAT overload（ACL 1 匹配 192.168.10.0/24，Gi0/1 outside）；PC11 ping 192.168.30.100 5/5 成功；`show ip nat translations` 出现 4 条 ICMP 转换（10.0.1.1 ↔ 192.168.10.10 ↔ 192.168.30.100）。
- 平台差异：vIOS 无 Serial 接口，题目中的串口 WAN 用 `Gi0/0-Gi0/2` 以太网替代；PPP CHAP 部分未在本次模拟验证，`TOP-T07-04` 人工评审表标为“部分”。

## eNSP 实测 T04/T05（2026-12-22）
- 在 Windows 7 虚拟机内运行 eNSP（`D:\Virtual Machines\Windows 7 x64\Windows 7 x64.vmx`，NAT 192.168.153.131）；`.topo` 的 `<line>` 已修正为设备 GUID 引用，链路可正常建立。
- **T04 静态路由主备路径**：初始仅 R1 默认路由时 PC1 ping PC2 0/5；按题目补齐 R1 主备静态路由（R1 主用 R2、备用 R3 preference 100）、R2/R3/R4/R5 去程/回程及 R4 经 R3 的 preference 100 备份路由后，PC1→PC2 5/5（tracert `R1→R2→R4→R5`），反向 `R5→R4→R2→R1` 正常；关闭 R2 两个上联口模拟 R2 故障后，R1/R4 切换到 preference 100 的 R3 路由，PC2 ping PC1 5/5，tracert `R5→R4→R3→R1`；恢复 R2 接口后回到主路径。证据：`ensp_verify_T04.json`。
  - 注意：若仅断开 R2-R4 单条链路，R1 的下一跳 R2 仍可达，普通浮动静态路由不会自动切换，需要 BFD/NQA 等检测（对应 TOP-T04-05 考点）。
- **T05 OSPF 单区域多路径**：初始接口配置但无路由时 PC1 ping PC2 0/5；配置 OSPF area 0 与 Router-ID 后等待 40s DR 选举，R1/R4 邻居 R2、R3 均 Full；PC1 ping PC2 5/5（直连 R1-R3 路径 ttl=126），PC1 ping PC3 5/5，路由表观察到去往 LAN3/LAN1 的等价路由双下一跳；关闭 R1 GE0/0/1 直连后，邻居 3.3.3.3 Down、R1 经 R2 的 OSPF 路由变为 cost 4，PC1 ping PC2 仍 5/5（tracert `R1→R2→R4→R3`）；恢复接口并等待收敛后，R1-R3 邻居 Full、直连路径与 cost 2 路由恢复。证据：`ensp_verify_T05.json`。
