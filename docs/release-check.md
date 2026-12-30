# 发布包校验

## 测试图片与发布隔离

用于回归的图片留在 Git 历史里。版本提交只保存 [测试图索引](../tools/test-images.json) 中的路径、原始提交和 SHA-256。普通运行不读取或下载测试图。

- 源码测试前执行 `python -I tools/test_images.py restore`。本地没有相应 Git 历史时，可显式加 `--fetch` 从本仓库固定提交恢复。已有图片必须匹配，工具不会覆盖本地改动。
- 新增测试图要先核对来源、脱敏和公开许可。只接受 `tests/fixtures/` 和 `tests/classic/` 下的 PNG、JPG、JPEG、WebP 小图，文件名使用英文字母、数字、下划线和连字符，扩展名小写。恢复目录默认忽略，不要强制添加未经审核的素材。
- 云端准备版本时，`tools/test_images.py stage` 只把上述已提交的测试图移出 Git 索引，保留磁盘文件并更新清单。批准前在可信主线上重新计算并逐文件比较，其他源码仍严格核对。仅预览不会改动文件。
- PR 回归和包内测试分别在临时检出或验过摘要的 ZIP 解压副本中还原图片，失败即停止。还原后的测试目录不能拿去分发。发布校验仍拒绝包中出现任何测试图片。

## 校验命令

正式版和本地便携测试包共用 `tools/verify_release.py` 的同一组检查。命令在仓库根目录运行，Windows 用 `py -3.12`，WSL/Linux 用 Python 3.11 及以上。除 CI 发布用法外均为只读，不删除、不改写任何文件，包括玩家配置。

| 用途 | 命令 |
| --- | --- |
| 构建前检查源码 | `python tools/verify_release.py --preflight --version v0.0.34` |
| 本地便携测试包（ZIP 或解压目录） | `python tools/verify_release.py --portable 包.zip --version v0.0.34-beta.1` |
| 只读复核正式发布目录 | `python tools/verify_release.py --check-only pyappify_dist --version v0.0.34` |
| CI 发布（会改动 pyappify_dist） | `python tools/verify_release.py pyappify_dist`，版本取 `GITHUB_REF_NAME` |

- 返回码 0 为通过，1 为校验失败，2 为参数或环境错误（例如读不到 git 提交）。每项结果逐行列出，失败项写明文件和原因。设置了 `GITHUB_STEP_SUMMARY` 时会把摘要写入 Actions 页面。
- `--version` 省略时取 `GITHUB_REF_NAME`，否则取源码 `VERSION`。发布通道默认取 `RELEASE_CHANNEL`，否则按版本号判断，可用 `--channel` 指定。
- 包内 `working/` 与 `--source-ref`（默认 `HEAD`）对比，工作区未提交的改动不算源码。模板审核摘要随源码变化，核对已发布的旧版本时请在该标签的检出中运行，并传 `--source-ref v0.0.33` 这样的标签。
- 非 Windows 环境无法读取启动器 EXE 的管理员清单，摘要会标「跳过」。正式发布在 Windows 运行，这一项必须通过。

## 检查内容

- **版本**：目标版本、打包源码 `VERSION`、界面显示版本、启动器 `app.json`、`pyappify-package.json`、更新索引、包名和安装包名必须一致。测试版不能进入稳定通道，正式包启动器不能默认跟随测试版更新，测试版不能生成安装包。
- **素材**：通用模板按 `assets/templates.sha256` 的审核摘要逐个核对文件名、内容和自动更新清单，不看总数。旅馆角色图与发布提交逐张一致。
- **受管文件清单**：`pyappify-package.json` 与包内文件一一对应，大小和摘要相符。清单不能接管 `app.json`、`update-settings.json`、`working/configs/` 等玩家数据，升级时保留用户设置。
- **源码**：`working/` 与发布提交逐文件一致（允许 Windows 检出的 CRLF），旧文件、漏文件和改动都会失败。
- **附件**：更新索引的文件名、大小和摘要与 ZIP 相符。正式版须有两个可区分的 PE 安装包和 `SHA256SUMS.txt`。本地便携测试包只核对包本身，允许上游生成的两个 `.cmd` 脚本。
- **路径**：条目只能是 `ok-sp.exe` 和 `data/apps/ok-sp/` 下的 `app.json`、`pyappify-package.json`、`pyappify-launcher.exe`、`python/`、`working/`，大小写须一致。`python/` 根目录只允许内置解释器的已知文件。拒绝大小写重名、`.` 或空路径段、以点或空格结尾、反斜杠、`:`、Windows 保留名和符号链接。解压目录中与 `ok-sp/` 并列的文件也会报出。
- **个人数据**：在整个包内拒绝待核验及归档记录、日志、录像和凭据文件（`python/` 中的 CA 证书 `cacert.pem` 除外），在包根、应用根、`python/` 根和 `working/` 根拒绝 `configs/`、`logs/`、`screenshots/`、`reports/` 等目录。`working/` 中审核清单以外的图片和压缩包按扩展名和文件头拒绝，任务本地日志和素材同样拒绝。
- **未覆盖**：只按路径、扩展名和文件头判断，不扫描文件正文，写进普通文本文件的令牌或账号无法发现。
- **运行要求**：正式包关闭 MCP，`pyappify.yml` 和启动器配置以管理员运行，原生启动器与受管副本一致。

## 云端一键发布

用手机浏览器或电脑登录 GitHub 即可。发布在 GitHub 托管的运行器上完成，本机可关机。使用仓库内置的 `GITHUB_TOKEN`，无需个人令牌。仓库需允许 Actions 创建 PR，Mirror 酱沿用已有配置。

1. 打开 [Actions → 云端一键发布](https://github.com/Xicheng-Z/ok-sp/actions/workflows/prepare-release.yml)，选择 `main`。版本号留空时末位加一，也可指定更高的正式版号。保留「创建版本 PR」勾选并点 **Run workflow**。取消勾选只生成预览。
2. 从运行摘要打开机器人创建的 `release/vX.Y.Z` 版本 PR。更新说明按已合入的 PR 自动生成，可在网页编辑 `CHANGELOG.md` 的新版段落。等最新 Windows 五组及汇总检查通过。
3. **唯一的发布确认**由仓库所有者在版本 PR 的 **Files changed → Review changes → Approve → Submit review** 完成。请勿手动合并版本 PR。要取消就直接关闭它。普通 PR 的批准、评论或关闭均不会发版。
4. 批准后在同一 Actions 入口查看「确认发布」的进度。机器人比对批准提交、主线及 Windows 检查，重算四个版本文件，自动 Squash 合并。合并结果的父提交和文件树都吻合才创建标签。随后直接调用 Windows 发布流程，完成打包、包内测试、附件复核和 GitHub Release，再调度 Mirror 酱文件及说明同步。分别检查两个同步任务的结果。

### 失败时怎么办

- 创建 PR 权限不足时，在仓库 Settings → Actions → General 中确认允许 Actions 创建 PR，随后重新运行准备步骤。同一版本已有分支只会复用，遇到不一致会停止，不会覆盖。
- 主线有新提交时，先在 GitHub 同步版本分支，核对新增改动和说明，等待新检查再批准。若只是在检查完成前过早批准，可在检查通过后重新运行失败的确认任务。批准后又改了版本分支，必须重新批准新提交。
- 合并后校验失败或标签冲突时，先核对合并提交、版本号和远端标签，禁止强推或移动标签。已创建标签但构建失败时，在「确认发布」中重跑失败的构建任务。若 Release 已发布，只有镜像失败，直接对该标签重跑相应的 Mirror 酱工作流。
- 保留原来的手动推送标签入口。手动运行「Windows x64 发布」仍仅演练。查看本地草稿可在干净的主线检出中更新 `origin/main` 和标签后运行 `python tools/prepare_release.py v0.0.42`。

## 发布流程

`release.yml` 先运行 `--preflight`，构建后运行 CI 发布用法，测试通过后再用 `--check-only` 复核，任一失败都不会执行发布步骤。新增通用图片需要同时更新 `IMAGES` 白名单或模板清单。

在 Actions 的「Windows x64 发布」选 `main`，填已有标签（如 `v0.0.36`）手动运行，可演练打包、五组包内测试，以及发布前的下载和复核，不会发布或同步到 Mirror酱。不同标签不能互用缓存，在 `main` 演练一次可让后续标签复用相同配置的启动器和下载文件。要强制完整构建，先把仓库的 Actions 变量 `RELEASE_NO_CACHE` 设为 `true`，运行后删除该变量。
