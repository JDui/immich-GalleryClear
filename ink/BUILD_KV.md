# KV 5.13.6 原生应用交叉编译与安装指南

> 目标：在 Windows 11 / WSL2 构建可在用户的 Kindle Voyage（KV，固件 5.13.6，WinterBreak2）上直接运行的 GalleryClear Ink。此文是 P0 构建规范及可执行的最小验证流程，不表示完整客户端或安装包已经完成。

## 1. 固定设备目标与禁止事项

| 项目 | 目标 |
| --- | --- |
| 设备 | Kindle Voyage (KV), 第七代，5.13.6 |
| 已确认 | Scriptlet 能执行 root 程序；约 512 MiB RAM |
| CPU/ABI 基线 | 32-bit ARMv7-A，EABI softfp（kindlepw2 工具链）；最终以设备探测结果为准 |
| 内核 | 同固件社区实机记录为 3.0.35-lab126；本机尚未探测确认 |
| 显示 | 1072×1448，300 PPI，灰阶 EPDC/Framebuffer |
| 输入 | 触摸及 PagePress：EV_KEY 104/109，必须实测 |
| 部署 | /mnt/us/galleryclear-ink/ + documents/GalleryClear Ink.sh |

优先选择 koxtoolchain 的 **kindlepw2**，其编译器前缀为 arm-kindlepw2-linux-gnueabi；不是 kindlehf（FW ≥5.16.3 的工具链）。不要编译 x86-64、AArch64、Windows PE、Android 或依赖新版系统 glibc 的 ELF，也不要更换 Kindle 内核、系统 libc、系统分区或越狱组件。

静态链接不是万能兼容措施：仍可能引用旧内核不支持的 syscall（如新时间接口、线程/随机数/事件接口），须实际启动并测试。Rust 最新 GNU target 的官方最低版本说明高于本机可能的内核版本，不能把 cargo build 成功当成兼容。先以 C99/兼容工具链打通，再评估 Rust；若 Rust std/依赖无法稳定运行，采用 C/C++ 或经实机验证的旧兼容运行时。Rust 不是必须达成的目标，稳定运行才是。

## 2. 获取本机环境

从 [tools/Voyage-Probe.sh](tools/Voyage-Probe.sh) 下载原始文件，复制到 Kindle USB 的 documents 目录，安全弹出后在图书馆点击。USB 根目录产生 galleryclear-ink-probe.txt。记录 uname、CPU features、内存、Framebuffer、输入设备、系统 loader/libc、LIPC 属性与工具是否存在。缺少 readelf 时，可在 USB 上另存 Kindle 已有的 /bin/busybox 副本，再在 PC 上 readelf；禁止替换设备文件。日志不包含 API Key。向 Codex 提供探测日志后再锁定 ABI、内核及库基线。

## 3. Windows / WSL2 获取源码及工具链

在 WSL2 的 Linux 家目录构建，不要在 /mnt/c 或 Kindle USB 盘直接编译。以下命令面向 x86-64 Ubuntu/Debian WSL；ARM 主机需使用适配其 host 架构的工具链。

```bash
sudo apt-get update
sudo apt-get install -y build-essential git curl ca-certificates file binutils zstd zip unzip pkg-config
mkdir -p "$HOME/src"
cd "$HOME/src"
git clone --branch ink --single-branch https://github.com/JDui/immich-GalleryClear.git
cd immich-GalleryClear
git branch --show-current
```

已 clone 时使用 git switch ink / git pull --ff-only，勿另建分支。若使用 Codex 现有 worktree，直接在该目录确认 ink 分支。

预编译工具链：选定官方 koxtoolchain 发布版 2026.08 的 kindlepw2.tar.zst（此处固定版本，不宣称最新）；核对发布页 SHA256。以下下载地址及哈希来自官方发布资产列表。若下载失败，不改用不匹配的 hard-float 工具链。

```bash
mkdir -p "$HOME/downloads"
cd "$HOME/downloads"
curl -fL --retry 3 -o kindlepw2.tar.zst https://github.com/koreader/koxtoolchain/releases/download/2026.08/kindlepw2.tar.zst
printf '%s  %s\n' '84bc8b4143796ba0c9e6306aefc596ca2e2685cf9174a285bb14f36425de8104' kindlepw2.tar.zst | sha256sum -c -
tar -tf kindlepw2.tar.zst | head -20
# 确认归档结构符合官方说明（x-tools/...）后解压到 HOME
tar -xf kindlepw2.tar.zst -C "$HOME"
export PATH="$HOME/x-tools/arm-kindlepw2-linux-gnueabi/bin:$PATH"
arm-kindlepw2-linux-gnueabi-gcc --version
arm-kindlepw2-linux-gnueabi-gcc -dumpmachine
arm-kindlepw2-linux-gnueabi-gcc -print-sysroot
```

若已安装匹配的工具链，直接使用其路径即可。若预编译资产不适合 host，则参考 [koxtoolchain](https://github.com/koreader/koxtoolchain) 的依赖说明，在 Linux 编译主机上构建：

```bash
cd "$HOME/src"
git clone --recursive https://github.com/koreader/koxtoolchain.git
cd koxtoolchain
git checkout 2026.08
git submodule update --init --recursive
./gen-tc.sh kindlepw2
```

从官方 README 安装源码构建所需的其他依赖。如果需要直接链接 Kindle 私有库，再按 [KindleModding SDK 指南](https://kindlemodding.org/kindle-dev/gtk-tutorial/prerequisites.html) 配置 kindlepw2 的 SDK/sysroot；优先使用独立 CLI 规避私有动态库 ABI。不要把 host 的 /usr/lib 混入目标链接。记录编译器版本、工具链 tag、sysroot 与编译参数。

## 4. 最小 ELF 与实机执行测试（现有源码可用）

先编译现有交互策略测试，再以相同源码交叉编译为 Kindle ELF。以下不是正式客户端，而是验证 CPU、链接器、内核、Scriptlet 的最小可交付物。

```bash
cd "$HOME/src/immich-GalleryClear"
mkdir -p ink/build/kv-smoke ink/dist
cc -std=c99 -Wall -Wextra -Werror -pedantic ink/core/test_policy.c -o ink/build/kv-smoke/policy-host
ink/build/kv-smoke/policy-host
export PATH="$HOME/x-tools/arm-kindlepw2-linux-gnueabi/bin:$PATH"
TC=arm-kindlepw2-linux-gnueabi
"$TC-gcc" -std=c99 -Wall -Wextra -Werror -O2 -march=armv7-a -mtune=cortex-a9 -mfpu=neon -mfloat-abi=softfp -static ink/core/test_policy.c -o ink/build/kv-smoke/policy-kv
file ink/build/kv-smoke/policy-kv
"$TC-readelf" -h -A -l -d -V ink/build/kv-smoke/policy-kv
```

先确认本机 CPU 探测支持这些指令集特性，否则调整编译参数。预期 ELF32、little-endian ARM/EABI5，目标静态 ELF 无 PT_INTERP / DT_NEEDED；链接动态库时，额外校验实际设备 loader、每个 NEEDED 库及 GLIBC/GLIBCXX 符号版本。禁止以 PC 的 ldd 执行目标 ELF，优先静态 readelf。若静态链接工具链缺库，按探测结果建立匹配的 sysroot，不在 Kindle 系统安装新 libc。即使 QEMU 用户态测试通过，也不能代替 3.0.35 内核及硬件测试。

从仓库根目录生成 Smoke 测试 ZIP：

```bash
mkdir -p ink/build/kv-smoke/package/documents ink/build/kv-smoke/package/galleryclear-ink-smoke
cp ink/build/kv-smoke/policy-kv ink/build/kv-smoke/package/galleryclear-ink-smoke/
cat > 'ink/build/kv-smoke/package/documents/KV Smoke.sh' <<'SH'
#!/bin/sh
OUT=/mnt/us/galleryclear-ink-smoke.log
BIN=/mnt/us/galleryclear-ink-smoke/policy-kv
{
    date
    uname -a
    id
    "$BIN"
    rc=$?
    echo "exit_code=$rc"
} > "$OUT" 2>&1
SH
sh -n 'ink/build/kv-smoke/package/documents/KV Smoke.sh'
(cd ink/build/kv-smoke/package && zip -r ../../../dist/GalleryClear-KV-Smoke.zip documents galleryclear-ink-smoke)
unzip -l ink/dist/GalleryClear-KV-Smoke.zip
```

将 Smoke ZIP 解压到 Kindle USB 根目录，安全弹出，点击 KV Smoke。读取 USB 根目录的 galleryclear-ink-smoke.log，预期包含 Ink policy: all assertions passed 和 exit_code=0。该测试不联网、不写 Immich、不改变 framebuffer 或系统设置。未得到该实机日志前，禁止把后续产物标为 KV 已兼容。

## 5. FBInk 构建、显示及输入验证

独立打包支持 kindlepw2 的 FBInk，不依赖用户已安装 KOReader。可在实机验证阶段借用已存在的 /mnt/us/koreader/fbink 来探测，不将其路径硬编码为发布依赖。若自行编译，根据 [FBInk README](https://github.com/NiLuJe/FBInk/blob/master/README.md) 选择固定版本、初始化其依赖，使用 kindlepw2 交叉环境和 make kindle（Kindle 静态精简发布目标）。例如在独立 FBInk 源码目录中设置 koxtoolchain 环境后执行：

```bash
source "$HOME/src/koxtoolchain/refs/x-compile.sh" kindlepw2 env
make kindle
```

该命令依赖所选 FBInk 版本的构建环境；先确认 Makefile 的交叉编译器、sysroot、依赖及输出路径，检查最终 fbink ELF，不接受 host ELF。下载或构建第三方组件必须固定版本、校验哈希并随发布物附许可证、声明及适用的源码提供方式；FBInk 为 GPLv3+，若采用链接方式须满足许可证要求。

P0 显示测试：只在应用已经获得显示控制权、且有可靠的原生界面恢复路径后运行。先检查 fbink --help；验证真实方向、完整 1072×1448 画布、灰度、局部刷新、全屏闪刷及 wait 机制。例如使用预先生成的全屏 PNG：

```sh
/mnt/us/galleryclear-ink/bin/fbink --help
/mnt/us/galleryclear-ink/bin/fbink -f -W GC16 -w --img /mnt/us/galleryclear-ink/test-frame.png
```

具体参数以打包版本帮助及实机结果为准。禁止把固定 sleep 当刷新完成；每次换图先用黑白反馈帧全屏刷新并等待完成，再显示下一张。删除/收藏反馈帧不同，锁屏全屏 cover 图不含任何 UI。

输入使用 evdev，枚举 /proc/bus/input/devices，检查能力与实际事件，不能猜 eventN。PagePress 参考 KOReader KV 映射 104/109；取得显示/输入所有权后，读取并保存 LIPC fsrkeypadEnable、fsrkeypadPrevEnable、fsrkeypadNextEnable，必要时临时启用，退出恢复。不得永久修改系统属性。验证电源键、系统 idle、磁吸盖的屏保事件及 native screensaver 接管；避免阻止真正 suspend，确保异常恢复。详见 [Ink 开发规范](README.md)。

## 6. 正式客户端的构建路线（P1 待实现）

优先 Rust + 独立 FBInk CLI；Rust 先使用候选 armv7-unknown-linux-musleabi 静态目标，仅做验证，不直接选 hard-float GNU target。现代 musl/std 和依赖同样可能不适配老内核。可试 cargo-zigbuild（需固定 Zig、Rust 及 crate 版本，确保 C 依赖也使用目标工具链）：

```bash
rustup target add armv7-unknown-linux-musleabi
cargo install cargo-zigbuild --locked
# 先安装已选定版本的 Zig，并在实际创建 Cargo.toml 后执行
cargo zigbuild --manifest-path ink/Cargo.toml --release --locked --target armv7-unknown-linux-musleabi
```

当前 ink/Cargo.toml 尚未创建，不能立即执行最后一行。通过 smoke 测试及真实文件 IO、时钟/线程、DNS、HTTP(S)、SQLite、图片解码、suspend/wake 后才采用此路线。静态二进制不应依赖系统 libssl；TLS 必须校验证书，不能为兼容关闭验证。若选择动态 GNU Rust，需要固定可证明支持该内核及 glibc 的 Rust 版本、兼容 sysroot 和 std，不能只靠改变 linker 降低 std 的运行要求。若 Rust 验证失败，使用 kindlepw2 编译 C/C++ 客户端；以 C99 交互策略为起点，独立编译与固定依赖，不引入新的系统库。每种路线均需重复真实设备验证。

## 7. 发布物契约

后续 Codex 实现可重复的 ink/scripts/build.sh、package.sh、verify.sh，构建仅本地生成 dist/，不自动发布未验证版本。目标包 GalleryClear-Ink-KV-<version>.zip，ZIP 根目录不再套一层文件夹：

```text
documents/
  GalleryClear Ink.sh
galleryclear-ink/
  bin/
    galleryclear-ink
    fbink
  config.example.conf
  fonts/
  licenses/
  VERSION
  SHA256SUMS
```

config.conf 由用户在本地从 example 复制；首次启动可在不存在时生成空模板并提示配置，绝不覆盖实际密钥、data/、cache/ 或 logs/。配置文件为 INI；不要 source/eval。Kindle 上使用绝对路径 /mnt/us/galleryclear-ink，启动脚本 LF，不带 UTF-8 BOM，检查存在性、架构及依赖，写入 logs/runtime.log，记录退出码。避免多实例，正常退出、SIGTERM、应用崩溃、唤醒等场景均需可靠恢复系统显示与输入所有权；不得将普通 shell trap 宣称为 SIGKILL 恢复。需要独立恢复监督机制时先在实机验证。禁止改写原生启动项、屏保设置、系统分区和越狱机制。

发布前检查所有 ELF 的目标、动态依赖、文件哈希、ZIP 内容、路径穿越、脚本语法、换行以及配置密钥泄漏。真实配置及数据库不进入 ZIP 或 Git。解压安装后仅修改 config.conf 的 base_url 和 api_key 即可，使用设备可访问的 NAS 局域网地址；运行无需新增 Docker 或依赖 KOReader。HTTP 明文传输密钥，请优先选择可验证证书的 HTTPS 和受限 API Key。

## 8. 实机故障定位与验收

| 现象 | 优先排查 |
| --- | --- |
| 点击脚本闪一下 | 启动日志、绝对路径、LF/BOM、文件存在 |
| Exec format error / Illegal instruction | ELF 架构、CPU 特性、ABI、链接对象 |
| 文件存在却 not found | PT_INTERP、动态 loader 与库是否存在 |
| GLIBC_x.y not found | 目标 sysroot 或编译器版本过新 |
| FATAL: kernel too old / ENOSYS | 内核及运行时最低支持、syscall 兼容 |
| PagePress 无反应 | evdev 真实事件、FSR 属性、原生 launcher 所有权 |
| 锁屏后原生屏保覆盖图片 | LIPC 屏保生命周期、framebuffer 所有权和真实休眠顺序 |
| 退出后原生 UI 不恢复 | 生命周期恢复与独立监督机制；暂停发布 |

验收顺序：主机测试 → 交叉编译及 readelf → 实机 Smoke 日志 → 显示和输入验证 → Immich 只读请求 → 可丢弃测试照片的回收站/收藏/撤销 → 真实休眠及异常退出。保存版本和实际日志，区分编译通过、模拟通过、实机通过。所有真实硬件验证尚未完成时，不得声称已有可安装的正式客户端。

## 来源
- [KindleModding 目标及 SDK](https://kindlemodding.org/kindle-dev/gtk-tutorial/prerequisites.html)
- [koxtoolchain 2026.08 发布资产](https://github.com/koreader/koxtoolchain/releases/tag/2026.08)
- [koxtoolchain 工具链与 ABI 参数](https://github.com/koreader/koxtoolchain/blob/master/refs/x-compile.sh)
- [KV 同固件社区内核记录](https://github.com/unrealJune/kindshare/blob/main/docs/COMPATIBILITY.md)（非本机实测）
- [Rust target support](https://doc.rust-lang.org/rustc/platform-support.html)
- [FBInk build](https://github.com/NiLuJe/FBInk/blob/master/README.md) / [CLI](https://github.com/NiLuJe/FBInk/blob/master/CLI.md)
