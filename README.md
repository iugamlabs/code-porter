# code-porter

[![PyPI - Python Version](https://img.shields.io/pypi/pyversions/code-porter)](https://pypi.org/project/code-porter/)
[![PyPI Version](https://img.shields.io/pypi/v/code-porter)](https://pypi.org/project/code-porter/)
[![CI](https://github.com/star-plan/code-porter/actions/workflows/ci.yml/badge.svg)](https://github.com/star-plan/code-porter/actions/workflows/ci.yml)
[![License](https://img.shields.io/github/license/star-plan/code-porter)](https://github.com/star-plan/code-porter/blob/main/LICENSE)

一个纯本地运行的代码库导入导出工具。它会在当前机器上扫描项目，优先将 Git 仓库导出为 git bundle，将非 Git 项目导出为 zip；导出完成后，可在另一台机器上基于 manifest 批量导入。

设计文档见 [docs/](./docs/README.md)（[产品设计](./docs/product-design.md) · [技术架构](./docs/tech-design.md)）。局部变更计划放在 [docs/changes/](./docs/changes/README.md)。

## 快速开始

### 普通用户：包管理器安装（推荐）

**前置条件：** 本机需已安装 [Git](https://git-scm.com/) 并加入 `PATH`（导出 / 导入 bundle 会调用系统 `git`）。

#### Scoop（Windows）

```powershell
scoop bucket add star-plan https://github.com/star-plan/scoop
scoop install code-porter
code-porter --help
```

#### Homebrew（macOS / Linux）

```bash
brew tap star-plan/tap
brew install code-porter
code-porter --help
```

### 普通用户：下载预编译二进制

不需要安装 Python 或 uv。打开 [GitHub Releases](https://github.com/star-plan/code-porter/releases)，按系统下载对应文件：

| 平台 | 文件 |
|------|------|
| Windows (x64) | `code-porter-windows-amd64.exe` |
| Linux (x64) | `code-porter-linux-amd64` |
| macOS (Intel) | `code-porter-macos-amd64` |
| macOS (Apple Silicon) | `code-porter-macos-arm64` |

```bash
# Linux / macOS
chmod +x code-porter-linux-amd64   # 或对应的 macOS 文件名
./code-porter-linux-amd64 --help

# Windows（PowerShell / cmd）
.\code-porter-windows-amd64.exe --help
```

可用 Release 中的 `SHA256SUMS` 校验下载文件。Windows SmartScreen 或 macOS Gatekeeper 可能拦截未签名程序：Windows 选「更多信息 → 仍要运行」；macOS 可右键 → 打开。

### 开发者：uvx 一行运行

无需手动装依赖，一行命令即可运行：

```bash
# 查看帮助
uvx code-porter --help
```

> `uvx` 是 [uv](https://docs.astral.sh/uv/) 自带的命令，如果尚未安装 uv，可参考 [uv 官方安装指南](https://docs.astral.sh/uv/getting-started/installation/)。

## 用法

### 扫描本地目录

```bash
# 默认：紧凑表格 + 汇总（适合人读）
uvx code-porter scan ~/code ~/lab

# 需要落盘时再写 JSON 文件
uvx code-porter scan ~/code ~/lab --json-output reports/local-scan.json

# 脚本/管道：只输出 JSON
uvx code-porter scan ~/code ~/lab --json

# 查看完整列（remote / clean / 大目录 / 完整原因）
uvx code-porter scan ~/code ~/lab --verbose

# 只看脏工作区项目（可重复 --status / -s，OR 关系）
uvx code-porter scan ~/code --status dirty
uvx code-porter scan ~/code -s dirty -s no-remote

# 按体积从大到小排序（可再加 --reverse / -r 反转）
uvx code-porter scan ~/code --sort size
uvx code-porter scan ~/code -S name -r
```

默认终端输出包括：

- 项目名称、类型、Git 状态（是否仓库 / remote / clean）
- 目录大小、推荐打包策略、是否值得导出
- 简短 Note，以及一行汇总（各策略数量、值得导出数量）

使用 `--verbose` 可额外看到 remote、clean、大目录、忽略目录与完整原因；使用 `--json` / `--json-output` 获取完整机器可读结果（含路径、remote URL 等）。

`--status` / `-s` 可选值：`dirty`、`clean`、`git`、`not-git`、`remote`、`no-remote`、`exportable`、`skip`、`bundle`、`overlay`、`zip`。

`--sort` / `-S` 可选值：`path`、`name`、`size`（默认大→小）、`type`、`package`、`export`（值得导出优先）。加 `--reverse` / `-r` 可反转该字段的自然方向。筛选（`--status`）先于排序。

### 导出 bundle/zip 归档

```bash
uvx code-porter export ~/code ~/lab ./exports/local-backup
```

### 导入归档

```bash
uvx code-porter import ./exports/local-backup/manifest.json ~/code/imported
```

### 清理可重建垃圾目录

#### 空间估算与进程保护

表格大小和排序沿用逻辑字节数。勾选列表的 `alone` 是单独删除一项的估算；最终确认按整组选项重算，不能将单项目估算直接相加。
JSON 的 `summary.pending_usage` 统计本次选择中仍待处理的项，`deleted_usage` 根据预览数据估算已成功删除的项。

| 字段 | 含义 |
| --- | --- |
| `unique_bytes` | 按设备和 inode 去重后的已分配空间，包括目录和链接自身，不跟随符号链接 |
| `retained_bytes` | 仍有硬链接留在选择范围外的占用，包括未选或被保护的目录 |
| `reclaimable_bytes` | 预计释放的空间，只有最后一个链接也在选择内才计入 |
| `logical_fallback` | 是否因平台缺少块统计而退回逻辑大小 |

估算不能识别快照、写时复制或所有仍被打开的文件。预览和执行期间请勿并发修改项目。
Linux 通过 `/proc` 检查当前可见进程的工作目录、可执行文件、文件描述符和内存映射。
常见开发运行时在项目目录内运行时，保留该项目的候选；普通进程直接占用候选目录时保留该目录。删除前重新检查，原生缓存命令只检查缓存路径的直接占用。
报告 `process_check` 为 `visible-linux-proc` 或 `unavailable`。权限、容器和 PID 命名空间会限制可见范围，其他平台不提供进程检测。
#### 逐目录选择与包管理器清理

```bash
# 仅处理勾选的目录，默认没有勾选项。执行前仍会确认。
uv run code-porter clean ~/code/my-app --pick --apply
uv run code-porter clean ~/code/my-app --pick -p deps --apply

# 下面只预览原生命令。路径参数是缓存根目录，不是项目目录。
uv run code-porter clean "$(uv cache dir)" --native uv
uv run code-porter clean "$(pnpm store path)" --native pnpm
uv run code-porter clean ~/.local/share/NuGet/http-cache --native nuget-http
uv run code-porter clean ~/code/my-app/.temp/nuget --native nuget-packages
```

普通扫描跳过归档、备份与已识别的包管理器内部目录。视频、设计稿、文档等会触发保留，第三方包自带样例也可能命中。
`--native` 单独运行，不递归处理项目。先检查缓存标记和工具解析的位置，预览只列出命令，不能逐文件预判结果。
确认路径后加 `--apply` 在终端交互执行，不支持 `--yes`。共享缓存可能影响其他项目，恢复依赖可能需要网络和私有源。

| 选项 | 行为 |
| --- | --- |
| uv | `uv cache prune` 回收过期项，保留有效缓存 |
| pnpm | `pnpm store prune` 回收未引用包，当前版本必须能解析到所给 store |
| nuget-http | 清空 dotnet 默认的 NuGet HTTP 缓存 |
| nuget-packages | **清空指定的整个 NuGet 包目录**。仅对子进程设置 NUGET_PACKAGES，要求标准包名/版本结构。请先备份不能重新获取的本地包 |

工具缺失、缓存路径不匹配或原生命令失败时停止，不回退到直接删除。其他受保护的包管理器目录需要另行处理。


迁移前建议按目录预览。扫描会递归发现传入目录下的项目，传入具体项目路径即可缩小范围。

```bash
uv run code-porter clean ~/code/my-app --sort size --no-interactive
uv run code-porter clean ~/code/my-app --json
uv run code-porter clean ~/code/my-app -p deps --apply
```

预览中的「保留」项在 JSON 中标为 `skipped`，`detail` 给出首个原因。`--yes` 也不会删除这些目录。
JSON 的 `summary.pending_count` 和 `pending_bytes` 仅统计待处理项，原有总数与总大小包含保留项。
Git 仓库内检查索引、HEAD 和忽略规则，node_modules 与 .next 还要求 package.json 和仓库内锁文件。
非 Git 项目没有这些 Git 保护。两种项目均保留命中配置、数据库、嵌套仓库等规则的目录。
对 node_modules/.pnpm 中触发文件名保护的普通文件，使用安装锁和本机 pnpm v3、v10 或 v11 标准 store 索引（v11 仅限已识别的 SQLite 文件表格式）核对包名、版本、相对路径、大小与内容摘要。匹配的依赖原件可以放行；无法核实或本地修改过的命中文件仍会保留整个目录。仅在本机核查，不联网，也不覆盖 Git、进程等其他保护。
删除前重新检查同一次调用的预览快照。单独运行下一条命令会重新扫描。
请先关闭开发服务，核实依赖能够恢复，并备份未提交的独有数据。规则不能识别所有本地修改，逻辑大小也可能包含硬链接共享空间。

```bash
# 默认 dry-run：列出 deps / cache / build 候选及体积
uvx code-porter clean ~/code

# 按逻辑体积从大到小排序
uvx code-porter clean ~/code --sort size
uvx code-porter clean ~/code -S project

# 交互终端会弹出 checkbox 勾选 profile，并询问是否立刻删除
# 非交互 / 脚本用法：
uvx code-porter clean ~/code -p deps --apply --yes
uvx code-porter clean ~/code -p deps -p cache --apply --yes
uvx code-porter clean ~/code -p all --apply --yes
```

Profile 说明：

- `deps`：`node_modules`、`.venv`、`venv`、`.uv-cache` / `uv-cache`、`gomodcache` 等可重装依赖（推荐）；以及含 `repositories.config` 的老 NuGet `packages`
- `cache`：`.next`、`.cache`、`.vs`、`__pycache__`、`gocache` 等各类工具缓存
- `build`：`dist`、`build`、`target` 等构建产物（风险更高，需有意选择）；以及紧挨 `.csproj` / `.fsproj` / `.vbproj` / `.sln` 的 `bin`、`obj`，和 VSTest 的 `TestResults`
- `all`：以上全部（仍永远不会删除 `.git`）

匹配按**目录名（basename）**，因此 `.tmp/uv-cache`、`.tmp/gocache` 这类嵌套缓存也会被识别；不会整目录删除可能混有业务文件的 `.tmp`。歧义名字例外：`bin` / `obj` 需父目录有 .NET 工程文件；`TestResults` 需邻居工程文件或目录内有 `.trx`；`packages` 需含 `repositories.config`。scan 体积与 zip 导出使用同一套规则，因此不会把脚本仓的 `bin/` 排除掉。

默认只预览不删除；必须显式 `--apply` 才会动手。非交互模式下 `--apply` 还需要 `-p/--profile` 与 `-y/--yes`。

默认列表顺序为 profile（`deps` → `cache` → `build`），同 profile 内按体积从大到小。可用 `--sort` / `-S` 改为 `size`、`project`、`name`、`path` 等；`--reverse` / `-r` 反转自然方向。

## 命令

| 命令 | 作用 |
|------|------|
| scan | 扫描本地目录，分析项目结构 |
| clean | 预览/删除可重建垃圾目录（node_modules、.venv 等） |
| export | 扫描并输出 bundle/zip 归档，以及 manifest.json |
| import | 根据 manifest.json 将归档导入到目标目录 |

## 当前打包策略

- 干净 Git 仓库：导出 git bundle
- 脏 Git 仓库：导出 git bundle，并额外导出工作区 overlay zip
- 非 Git 项目：导出 zip

## 说明

- 默认会排除 node_modules、.venv、dist、build、target、.next、.cache、.vs、.git；.NET 的 `bin`/`obj`/`TestResults` 按邻居规则排除，不会全局匹配名为 `bin` 的目录
- scan 将 `*.csproj` / `*.fsproj` / `*.vbproj` / `*.sln` / `*.slnx` 识别为 dotnet 项目；无 git 时多个 csproj 会收束到最近的解决方案文件
- scan 与 export 支持 `--large-dir-threshold-mb` 调整大目录阈值
- scan 默认只输出紧凑表格与汇总；`--json` 纯 JSON，`--json-output` 写文件，`-v/--verbose` 显示完整列，`-s/--status` 按状态筛选
- clean 默认 dry-run；交互终端可用 checkbox 勾选 profile；`--apply` 真删，非交互需 `-p` + `-y`
- scan、export、import 会在终端显示进度条，减少长任务等待焦虑
- 导出 zip 时会读取项目根目录的 .gitignore，并叠加默认排除目录
- bundle 导入后如果存在 overlay zip，会在 clone 后覆盖工作区文件，以保留未提交改动
- import 遇到已存在目录时默认跳过，可用 `--on-existing replace` 覆盖

## 开发者

```bash
# 克隆仓库后，使用 uv 同步依赖
git clone https://github.com/deali/code-porter
cd code-porter
uv sync

# 运行
uv run code-porter --help
```

## 发布

```bash
# 本地构建并上传到 PyPI
uv build
uv publish
```

打 `v*.*.*` 标签推送后，GitHub Actions 会：

1. 运行测试并发布 wheel/sdist 到 PyPI  
2. 在 Windows / Linux / macOS 上用 PyInstaller 构建 standalone 二进制  
3. 创建 GitHub Release，附带各平台二进制与 `SHA256SUMS`  
4. （可选）若配置了 `PACKAGING_TOKEN`，通知 [star-plan/scoop](https://github.com/star-plan/scoop) 与 [star-plan/homebrew-tap](https://github.com/star-plan/homebrew-tap) 立即同步；否则对方按 cron 自动拉取 Release
本地预览二进制（需 dev 依赖）：

```bash
uv sync --group dev
uv run pyinstaller --noconfirm --clean packaging/code-porter.spec
# 产物：dist/code-porter 或 dist/code-porter.exe
```
