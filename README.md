# Markdown Viewer

一个基于 Qt（PySide6）的 Windows Markdown 桌面阅读器，内置 DeepSeek 双语翻译。

## 功能

- Markdown 文件打开与 HTML 预览
- DeepSeek API 配置（API Key 存于 `%APPDATA%\MarkdownViewer\settings.json`，Windows DPAPI 加密保护）
- 选中 / 全文翻译，翻译进度反馈
- 译文按 Markdown 样式渲染
- 原文 / 译文滚动联动
- 可持久化的浅色 / 深色模式（覆盖全部界面元素，Windows 原生标题栏同步切换）
- 右侧译文栏、源码栏可独立显示 / 隐藏（隐藏后预览区自动扩展，恢复时还原宽度；状态持久化，默认两栏都隐藏）
- 源码栏行号（随文档自动扩宽，深浅色自适应）
- 苹果风格自绘跟随滚动开关（绿色 / 灰色 + 180ms 缓动动画）
- 圆角卡片式界面：22px / 28px 圆角、统一留白与配色、分段式模式按钮、细半透明滚动条

**尚未实现（计划中）：**

- 目标语言选择
- 搜索与文档目录
- 源码 / 预览 / 分屏切换
- 完整的图片与链接渲染
- 翻译分段并发与更精细的滚动对齐
- 右键菜单

## 运行

双击 `launch-qt.cmd`，或直接用 Python 运行 `markdown_viewer_qt.pyw`。

依赖：PySide6 6.11.1、Markdown 3.10.3。

## 安装包

```text
release-qt\MarkdownViewerSetup.exe
```

SHA-256：`DEFE70541B33B2F11677C0BA7139621C1C6A612B0B0F1D1791F3A3A00FAE1335`

安装器使用独立的 App ID / ProgID（`MarkdownViewer` / `MarkdownViewer.Document`），默认安装到 `%LOCALAPPDATA%\Programs\Markdown Viewer`，并注册 `.md` `.markdown` `.mdown` `.mkd` 文件关联、桌面与开始菜单快捷方式。支持静默安装：

```text
MarkdownViewerSetup.exe --silent --install-dir "<path>" --no-launch
```

## 项目结构

- `markdown_viewer_qt.pyw` — 应用主程序
- `installer\installer_ui_qt.py` — 安装向导
- `assets\generate_icon.py` — 图标生成脚本（输出 `.ico` 与预览图）
- `dist-qt` — 打包后的应用目录
- `release-qt` — 最终安装程序输出目录

旧 Tkinter 实现已移至同级目录 `E:\CUBE18\markdown viewer-tk-legacy`（含 Tk 源码、旧安装器、注册表关联脚本、构建产物），已归档不再维护。

## 路线图

补齐目标语言选择、搜索与目录、分屏视图等后，发布第一个正式版。

---

# Markdown Viewer

A Qt (PySide6) based Windows Markdown reader with built-in DeepSeek bilingual translation.

## Features

- Markdown file opening with HTML preview
- DeepSeek API configuration (API Key stored in `%APPDATA%\MarkdownViewer\settings.json`, protected with Windows DPAPI)
- Selection / full-document translation with progress feedback
- Translation result rendered as Markdown
- Bidirectional scroll sync between original and translation
- Persistent light / dark mode (applied across the whole UI, syncing the Windows native title bar)
- Independently show / hide the translation panel and the source pane (the preview expands when hidden and restores its width on return; visibility is persisted, both hidden by default)
- Line numbers in the source pane (auto-widening, theme-aware)
- Apple-style self-drawn follow-scroll switch (green / gray with 180 ms easing animation)
- Rounded card UI: 22px / 28px corner radii, unified spacing and colors, segmented mode buttons, slim translucent scrollbars

**Not yet implemented (planned):**

- Target language selection
- Search and document TOC
- Source / preview / split view switching
- Full image and link rendering
- Chunked concurrent translation with finer scroll alignment
- Context menu

## Run

Double-click `launch-qt.cmd`, or run `markdown_viewer_qt.pyw` with Python.

Dependencies: PySide6 6.11.1, Markdown 3.10.3.

## Installer

```text
release-qt\MarkdownViewerSetup.exe
```

SHA-256: `DEFE70541B33B2F11677C0BA7139621C1C6A612B0B0F1D1791F3A3A00FAE1335`

The installer uses its own App ID / ProgID (`MarkdownViewer` / `MarkdownViewer.Document`), installs to `%LOCALAPPDATA%\Programs\Markdown Viewer`, and registers `.md` `.markdown` `.mdown` `.mkd` file associations plus desktop and Start menu shortcuts. Silent install is supported:

```text
MarkdownViewerSetup.exe --silent --install-dir "<path>" --no-launch
```

## Project Layout

- `markdown_viewer_qt.pyw` — application source
- `installer\installer_ui_qt.py` — installer wizard
- `assets\generate_icon.py` — icon generator (writes the `.ico` and a preview sheet)
- `dist-qt` — packaged application directory
- `release-qt` — final setup executable output

The former Tkinter implementation has been moved to the sibling folder `E:\CUBE18\markdown viewer-tk-legacy` (Tk source, old installer, file-association scripts, build artifacts) and is archived, no longer maintained.

## Roadmap

Ship the first stable release once target-language selection, search / TOC, and split view land.
