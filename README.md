# 成都电信 IPTV 组播源

成都电信 IPTV 组播频道表（190 频道 / 214 地址 / 8 分组），按天探测后更新。
数据来源：电信官方组播列表 + 本机实测（无流地址剔除），EPG 采用老张 EPG。

## 文件说明

| 文件 | 用途 | 说明 |
|---|---|---|
| `dx.m3u` | 首选播放列表 | 含回看（catchup + playseek）源，4K 源优先 |
| `dx.txt` | 分组文本 | 8 分组：央视/卫视/数字/四川/地方/BesTV/iHOT专区/其他 |
| `telecom.m3u` | 旧版存档 | 51zmt 版本，仅参考 |

## 订阅地址

- Gitee（国内访问快，推荐订阅这个）
  - m3u：`https://gitee.com/buildyuan/iptv/raw/main/dx.m3u`
  - txt：`https://gitee.com/buildyuan/iptv/raw/main/dx.txt`
- GitHub（备用镜像）
  - m3u：`https://raw.githubusercontent.com/buildyuan/iptv/main/dx.m3u`
  - txt：`https://raw.githubusercontent.com/buildyuan/iptv/main/dx.txt`

## 使用前提

1. 光猫的 ITV/IPTV 口接路由器 WAN 口（或路由器支持 IGMP Proxy / udpxy 转发组播）
2. 观看设备与路由器 LAN 口互通，且支持组播（`rtp://239.94.x.x:5140`）
3. 擅自把 ITV 口当普通网口用会不通，请先确认接线

## 播放器与 EPG

- 推荐 **酷9**：m3u 用 `dx.m3u`，EPG 选 DIYP 模式，地址填 `http://epg.51zmt.top:8000/api/diyp/`
- 频道名与老张 EPG 的 tvg-name 一致，可正常拉取节目单（约 97 个频道有数据）
- 回看：用 m3u 自带的 `catchup-source`（rtsp playseek），txt 无回看

## 更新说明

- 手动/定时脚本在本地跑：抓官方 JSON → 全量探测 → 生成 → 校验存活率 → 覆盖并双推
- 频道名、分组、回看源随探测结果变化，请直接重新订阅而非手动改文件

## 免责声明

仅供个人学习与自用，所有源均来自公开渠道，不存储、不分发任何节目内容，请于 24 小时内删除，不得商用。
