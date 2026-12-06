# Bundled components

LuaJIT, Lua modules, SQLite, image codecs and the font were taken from the Kindle PW2/Voyage build of [KOReader 2026.07.1](https://github.com/koreader/koreader/releases/tag/v2026.07.1). GalleryClear uses its own package paths.

The release tag and [KOReader base](https://github.com/koreader/koreader-base) identify the component sources and build recipes, including upstream source revisions and any KOReader patches.

| Component | License and source |
| --- | --- |
| FBInk | GPL-3.0-or-later. [Corresponding FBInk source with submodule revisions](https://github.com/NiLuJe/FBInk/tree/bab62e9). See `GPL-3.0.txt`. |
| LuaJIT | MIT. [Source and copyright notice](https://github.com/LuaJIT/LuaJIT/blob/v2.1/COPYRIGHT). |
| LuaSocket | MIT. [Source and copyright notice](https://github.com/lunarmodules/luasocket/blob/master/LICENSE). |
| dkjson | MIT. The shipped `lib/dkjson.lua` includes its copyright and license. [Source](https://dkolf.de/dkjson-lua/). |
| SQLite | Public domain. [Source and copyright statement](https://sqlite.org/copyright.html). |
| libwebp and libsharpyuv | BSD-style. [Source](https://github.com/webmproject/libwebp). |
| libjpeg-turbo | IJG, BSD-style and zlib licenses. [Source and notices](https://github.com/libjpeg-turbo/libjpeg-turbo/blob/main/LICENSE.md). |
| Noto Sans CJK SC | SIL Open Font License 1.1. `GalleryInk.otf` contains a subset for this UI. See `NotoCJK-LICENSE`. [Source](https://github.com/notofonts/noto-cjk). |

FBInk was compiled without source modifications. With the pinned submodules and the kindlepw2 2026.08 toolchain on `PATH`:

```sh
make -o libi2c.built staticlib CROSS_TC=arm-kindlepw2-linux-gnueabi \
  KINDLE=1 MINIMAL=1 BITMAP=1 IMAGE=1 OPENTYPE=1 PIC=1 FBINK_VERSION=bab62e9
```

`ink/client/screen.c` and `ink/client/policy.c` link against the resulting PIC archive to build `libgallery-native.so`.
