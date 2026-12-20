# 08 · 网络拓扑与接线说明

本仓库的路由器端自动更新与订阅播放依赖下面的双线拓扑；网络隔离、组播与回看路由的具体部署由
`openwrt-iptv-playbook` 负责（`preflight / apply / verify / rollback` 脚本与配置模板）。
本图只说明物理接线、两种接入方案的差异与不采用单线复用的原因，不记录真实 MAC / STBID / 账号与节点地址。

![光猫到 OpenWrt 路由器的网络拓扑接线图](images/network-topology.svg)

## 1. 物理接线

| 线路 | 起点 | 终点 | 作用 |
|---|---|---|---|
| 网线① | 光猫 LAN1（上网口） | 路由器 WAN 口 | PPPoE 拨号上网（主路由表） |
| 网线② | 光猫 LAN2（iTV 口） | 路由器 lan1 | IPTV 专网：组播直播 + RTSP 回看 |
| 局域网 | 路由器 lan2 / lan3 / Wi-Fi | 电视、电脑等 | 看直播、回放与日常上网 |

- 光猫保持桥接、只读、零改动；机顶盒可以不接，由 OpenWrt 侧克隆机顶盒身份接入 iTV 专网。
- 路由器只需接两根线：一根上网、一根 IPTV 专网；两者在路由器内由 OpenWrt 分流。

## 2. 两种方案对比

| 项目 | 方案一：直接双线连接（未做 ITV 隔离） | 方案二：加入 OpenWrt（当前采用） |
|---|---|---|
| 物理接线 | 同：光猫 LAN1 → WAN，LAN2 → lan1 | 同：光猫 LAN1 → WAN，LAN2 → lan1 |
| 路由器内部 | lan1 与 lan2 / lan3 / Wi-Fi 同在 br-lan，仅作普通桥接 | lan1 移出 br-lan 建独立 br-itv；OpenWrt 做 ITV 隔离与策略路由 |
| 组播直播 | 可看，但组播泛洪到所有 LAN 口与 Wi-Fi | 可看；igmpproxy 按需转发，未点播时全屋组播 ≈ 0 |
| 回放（RTSP） | 不可用：回看只走 ITV 专网，没有 itv 接口与路由表 100 承接 | 可用：回看网段按 ip rule 查路由表 100，经 br-itv → 光猫 iTV 口；表 100 默认路由由 itv 的 DHCP 自动维护 |
| 泛洪与 Wi-Fi | 泛洪；组播占满空口，一开电视全屋卡 | 不泛洪；br-lan 开 igmp_snooping / multicast_querier，Wi-Fi 组播转单播 |

- **直播**：只有客户端点播某个组播组时，`igmpproxy` 才把该组从上游 `itv` 转发到下游 `br-lan`。
- **回看**：路由表 100 的默认路由由 `itv` 接口的 DHCP 下发，换租约 / 换网关后自动跟随，不写死静态网关。
- **上网**：`pppoe-wan` 仍走主路由表；回看与组播走 ITV 侧，互不影响。

## 3. 不采用单线复用的原因

1. **需要光猫超级密码**：单线复用要把上网与 IPTV 的 VLAN / 端口绑定改到同一根线上，必须登录光猫管理员 / 超级管理员账号修改配置，普通只读账号做不了。
2. **避免与电信装维扯皮**：不改光猫桥接与端口绑定，减少日后宽带 / IPTV 故障时与装维之间「是不是你改过光猫」的责任争议；光猫全程只读、零改动。
3. **代价很小**：只是多接一根网线（光猫 LAN2 → 路由器 lan1）；路由器侧配置可备份、可验证、可回滚（见 `openwrt-iptv-playbook`）。

## 4. 与本仓库脚本的关系

- `router-scripts/router/fetch-channels.py` 与 `run-daily.py` 依赖上述前提：`itv` 接口能拿到运营商内网地址、路由表 100 与回看规则已就绪（由 `openwrt-iptv-playbook` 搭建）。
- 抓取期间临时加的策略路由与回看规则共用同一张表，结束必删；详见 `docs/01-environment.md` 与 `docs/05-sync-and-auth.md`。
