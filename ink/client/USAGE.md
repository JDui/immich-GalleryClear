# GalleryClear Ink for Kindle Voyage

测试安装包面向 Kindle Voyage 固件 5.13.6，使用 Scriptlet 启动。

1. 将 ZIP 解压到 Kindle USB 根目录。已有配置保存在 `galleryclear-ink/config.conf`。新安装可从 `config.example.conf` 复制后填写 `base_url` 和 `api_key`。
2. 安全弹出 Kindle，连上能访问 Immich 的 Wi-Fi，在图书馆点 **GalleryClear Ink**。
3. 点 **删除** 或 **收藏** 标记当前照片，再点 **下一张** 提交。删除移入 Immich 回收站，收藏加入 `iCCollection`。未标记时点 **下一张** 只记已过片。点 **重抽一张** 放弃标记；点 **上一张** 尝试撤销此客户端提交的上一笔操作。
4. 双击图片区切换放大，放大后可以拖动。PagePress 如可用，分别触发上一张和下一张。点顶部状态栏打开 Kindle 原生快捷操作，调完亮度后点面板外返回。右上角 **退出** 返回图书馆。

客户端使用同一局域网内的 HTTP Immich 接口。当前照片、标记、撤销历史和待确认操作存入 `galleryclear-ink/data/gallery.db`，主数据库上限 2 MiB。预览独立保存在固定 6 个槽位，每个最多 2 MiB。升级时会迁移使用频率较高的近期预览，然后压缩原数据库。若服务器结果待确认，点 **下一张** 核验并重试，或点 **上一张** 尝试撤销。启动异常可查看 `galleryclear-ink/logs/runtime.log`。

状态栏的已看和收藏读取 Immich 中的 `immichClearSeen` 和 `iCCollection` 相册数量。客户端打开时以及提交或撤销操作后会重新读取。锁屏唤醒后会完整闪刷一次。

锁屏图、PagePress 与退出恢复须在设备验收。
