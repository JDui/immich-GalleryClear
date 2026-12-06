# GalleryClear Ink 开发约束

先读 README.md 与 BUILD_KV.md，严格执行 kindlepw2 工具链、旧内核兼容验证、实机 Smoke 与发布门槛，严格以其布局、刷新顺序、真实休眠全屏照片、PagePress 和事务规则为准。仅在 ink 分支/ink/ 内工作，保持主分支与原版 Web 业务不变。优先 P0 实机探测、工具链和显示/输入/电源验证，再实现 API、缓存、事务及 UI。禁止伪造实测结果，禁止依赖 KOReader 运行（可参考或独立打包兼容 FBInk），禁止额外服务或永久删除。安装包最终为 USB 根目录解压 + documents/GalleryClear Ink.sh，config.conf 为用户本地文件，更新不得覆盖。必须在推送前审阅 diff 并运行适用测试；真实硬件未验证的能力明确标记。不要额外创建分支。
