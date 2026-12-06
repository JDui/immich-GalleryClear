# Immich GalleryClear Ink — Kindle Voyage 专用单图客户端

当前阶段：P0 设计基线、只读实机探测与可测试交互策略。不是完整可安装客户端。后续在本分支独立实现，保持原 Web/Docker 版文件不变。

## 编译与部署

先阅读 [KV 5.13.6 交叉编译与安装指南](BUILD_KV.md)。该指南固定 kindlepw2 工具链、旧内核兼容性验证、现有 C99 策略的交叉编译 Smoke ZIP、FBInk 及最终发布结构；完整 Rust/C 客户端尚待实现。以实机日志作为兼容性依据，不使用 kindlehf 或默认最新版 GNU Rust target 冒充可运行产物。

## 目标设备
Kindle Voyage（KV / Voyage，用户简称 VK），固件 5.13.6，WinterBreak2，Root 和 Scriptlet 已由实机日志证实。1072×1448 竖屏。约 512 MB RAM。直接访问局域网 Immich，零新增服务。优先 Rust 原生客户端 + FBInk；实际 ABI、旧内核、工具链及输入映射须通过 probe 确认。core/policy.h 是可移植 C99 参考交互核心，不锁死最终运行时语言。

## 布局（按用户线框图）
- 顶部状态栏：左侧 `002/485 | 已过片3.7w张 | 已删除4.7k张 | 已收藏522张`；右侧 `17:55 | 85% 电池图标`。示例非实际统计。默认 64px 高，实机按字体可读性调整。页码指当前随机抽取的源页与可知总页数；未知总数显示 ?，不得伪造。计数为已确认操作，避免与服务器计数混淆。
- 中央图片区：占据剩余空间，保持比例 contain；双击以触点为中心放大 200%，再双击复原，放大时允许拖拽查看。边缘钳制；不可因图片手势触发操作按钮。
- 底部单行五等宽操作：上一张 / 删除 / 重抽一张 / 收藏 / 下一张。默认 96px 高，左右对称。删除与收藏仅为互斥待提交标记，黑底白字表示选中；重复点击取消。下一张提交当前标记并前进，无标记则保留。重抽放弃待提交标记，不执行删除/收藏。上一张遵循原项目上一轮回滚语义：恢复上一张及本客户端实际提交的操作；失败或状态不明时明确提示，不伪装回滚成功。
- 不采用淡入、滑动、弹性、进度动画、持续重绘。只按事件更新；时钟/计数等只刷相应区域。

## PagePress / WhisperTouch
参照 KOReader KindleVoyage:init：EV_KEY 104=上一张，109=下一张；发现真实设备并校验，不硬编码 eventN。左右两侧同功能键映射一致。按下 value=1 触发，忽略 value=2，释放 value=0 解锁；默认 250ms 全局去抖，忙碌、锁屏不接受导航，禁止自动重复。触控按钮与实体键共享同一事件队列、同一事务入口。唤醒重同步按键状态，避免遗失 release 后卡键。
启动时读取并保存 com.lab126.deviced 的 fsrkeypadEnable、fsrkeypadPrevEnable、fsrkeypadNextEnable；确认拥有显示/输入后按需启用，退出恢复原值。已知原生 launcher 也可能禁用压感键，不仅 framework stop 时发生。无法读取或恢复属性时不擅自写入系统设置，记录并回退触控。禁止把删除或收藏直接绑定到实体键。

## 翻图与刷新时序
先准备下张图像，再冻结当前 Asset UUID 和标记、持久化事务。无可用下一张或无法持久化时不发送新写操作。正常切换为一个短暂中性空白/方向提示帧；删除为醒目的叉/垃圾桶，收藏为心形/星标，均使用纯黑白，不靠颜色区分，不显示尚未确认的成功文案。
1. 绘制整屏反馈帧（不要局部叠加到旧照片）。
2. 请求全屏 GC16 flashing refresh 并等待完成，校验返回码。FBInk CLI 可用 -f -W GC16 -w；需以设备自带版本 help 与实测为准。
3. 仅在完整刷新屏障成功且未锁屏时绘制下一张完整页面；使用高质量灰阶更新，避免无意义的第二次闪屏。每次前进、后退、重抽都执行该屏障，不能用 sleep 固定延时冒充刷新完成。
4. 异步写操作按 UUID + journal 执行；计数只在服务器核验后更新，失败保留重试/撤销入口。刷新失败不得重复发送删除请求。

## 锁屏 / 唤醒（硬性要求）
- 实际电源键、磁吸盖、系统 idle 触发的 goingToScreenSaver / outOfScreenSaver 生命周期，不是仅模拟隐藏 UI。
- 锁屏前先冻结交互、保存当前照片 UUID、待提交标记、缩放/焦点、导航和事务状态；停止新请求与预取。使用已解码的当前照片生成独立 1072×1448 全屏帧，以 cover 等比填充、居中裁切，绝不拉伸；无状态栏、操作栏、时钟、电量、文件名、标记、锁图标、进度或黑白边框。横图也 cover；解锁恢复原来的 contain/200% 模式及焦点。
- 真实休眠前提交该帧、全屏 GC16 闪刷并等待完成。正确接管并抑制 native screensaver 覆盖，仅限应用持有显示期间；参考 KOReader 的 blanket/screen saver 生命周期。必须验证固件上的事件顺序、所有权与恢复。不得用周期性重绘与保持 CPU 常醒对抗原生屏保，也不得持久修改系统启动项或屏保配置。
- 若锁屏发生在导航/网络回调中，当前显示的照片成为锁屏图；禁止反馈帧、下一张、状态栏或后台回调覆盖锁屏。已发出的事务可核验记录但不得刷新 UI；未提交标记不因锁屏而生效。解锁恢复相同照片和操作状态，已持久化的导航事务通过 journal 继续/核验，不重复执行。
- 唤醒仅恢复一次正常 UI，并且不新增已阅记录、不自动翻页。忽略锁屏期 PagePress/触控输入。无定时刷新、无常驻 Wi-Fi 唤醒。允许系统正常休眠。
- 如果系统接口或 native screensaver 接管尚不能验证，则不能宣称锁屏功能达标。失败时优先恢复原生屏保及系统可用性，记录错误。退出/崩溃/超时恢复所有临时系统状态。
- 退出应用必须释放输入、显示与电源事件订阅，恢复原生 framework/blanket/screensaver、PagePress 属性。不要停用 powerd。

## Immich / 持久化
读取 /mnt/us/galleryclear-ink/config.conf（INI，绝不 source/eval），API Key 仅 x-api-key header，禁止日志/URL/提交泄露；局域网 HTTP 明文风险，建议 HTTPS 和最小权限密钥。原项目 app/immich_client.py、app/main.py、app/models.py 为业务参考。随机页再随机页内图片，三种过滤模式，共用 immichClearSeen 与 iCCollection。预加载不写已阅；真正提交筛选后才记已阅，重抽不提交新操作。默认仅 IMAGE，严格过滤，耗尽提示，可配置旧版回填。预览图优先，不默认下载原图，支持 JPEG/WebP 并保留方向。
删除固定 DELETE /api/assets，body 含 ids 与 force:false；禁止永久删除。恢复优先 POST /api/trash/restore/assets，依实际 Immich 版本验证。外部图库等情况需核验服务器实际状态。收藏新增关系记录所有权，撤销只移除本次新增关系，不误动已有相册关系。
SQLite 持久化事务、当前图、历史及计数；按服务器/用户隔离缓存和状态。预取 5 张、历史 3 张、并发 2、磁盘 128MB，运行内存目标 ≤64MB、峰值 ≤96MB（待实测）。禁止无界读图、并发写入和对真实图库做自动破坏性测试。

## P0 实测及验收
1. 将 tools/Voyage-Probe.sh 复制到 Kindle documents 并点击，USB 根目录生成 galleryclear-ink-probe.txt；只读，不修改系统。
2. 交叉编译 Hello World；验证 FBInk 整屏/局部刷新和等待完成。验证 PagePress 四个压感位置及长按、快速交替、休眠后唤醒。
3. 用可丢弃测试图片验证五按钮、互斥标记、实际回收站/收藏/撤销；断网、超时、重复回调、冷启动。
4. 实机验证电源键、自动休眠、磁吸盖（如可用），锁屏必须为无 UI 全屏照片且不被原生屏保覆盖；休眠/唤醒各重复至少 20 次，测试锁屏发生于预加载、写请求和翻图刷新期间；确认解锁仍是同一照片、原标记和焦点，退出后原生屏保正常。
5. 记录每阶段编译/模拟器/实机结果，未测试不得标记通过。

主机策略测试：
```sh
cc -std=c99 -Wall -Wextra -Werror -pedantic ink/core/test_policy.c -o /tmp/ink-policy-test
/tmp/ink-policy-test
```
该测试只验证交互状态、按键去抖、锁屏帧标志和刷新屏障契约，不验证真实驱动、电源事件或 Immich API。

参考：
- https://github.com/koreader/koreader/blob/master/frontend/device/kindle/device.lua
- https://github.com/koreader/koreader/pull/16304
- https://github.com/NiLuJe/FBInk/blob/master/CLI.md
