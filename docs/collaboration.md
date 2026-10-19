# 协作与两台设备迁移

代码、研究资料和设备运行环境各有自己的保存方式：Git 同步源码；私有 Release 保存可校验的资料快照；每台电脑运行自己的本地服务和模型登录环境。

## 账号如何使用

- **同一个人使用两台电脑**：可以在两台设备登录同一个 GitHub 账号，分别克隆仓库，各自保存本地工作副本。两台设备的登录授权分别完成。
- **不同的人一起开发**：每人使用自己的 GitHub 账号，由仓库所有者在仓库设置中邀请协作者，并分配适当权限。各自提交代码，便于辨认作者和审查改动。
- 模型账号与 GitHub 账号是两套独立环境。每台设备分别准备并登录 Codex CLI，不复制另一台设备的登录文件，不把登录状态或访问令牌写进源码、快照或提交记录。

## 代码协作

本项目按步骤同步更新：代码、配置、文档或修复的每个可独立验收步骤，在必要检查通过后立即从本地 Git 提交并推送，核对远程提交后再报告同步完成，不等整项任务结束。只提交该步骤相关改动；只读查询和未产生持久改动的检查不创建空提交。上传已获用户持续授权，无需每次重新确认；推送失败时说明本地状态与原因。

步骤涉及原件、历史结果或证据库等持久运行资料变化时，待写入结束，生成与源码提交对应的一致快照、清单和校验值，上传到私有 Release 并核对远端大小与指纹。只有源码或临时文件变化时，不重复上传旧资料快照。

先克隆私有仓库，再按照 [README](../README.md) 安装 Python 3.12 依赖。每台电脑使用自己的 `.venv`，不通过 Git 搬运虚拟环境。

开始修改前先拉取最新代码；为一项改动建立一个分支：

```powershell
git switch main
git pull --ff-only
git switch -c feature/my-change
```

修改后运行与改动有关的测试，核对需要提交的文件，再提交和推送该分支：

```powershell
git status
git diff
git add README.md
git commit -m "Describe the completed change"
git push -u origin feature/my-change
```

上面的 `git add README.md` 是指定文件的示例，按实际改动替换。通过 GitHub 的 Pull Request 审查并合并分支；同一个人在两台电脑上也可以采用这个流程。

另一台电脑需要继续同一分支时：

```powershell
git fetch origin
git switch feature/my-change
git pull --ff-only
```

尚未在该电脑建立分支时，可使用：

```powershell
git switch --track origin/feature/my-change
```

先保存或提交当前改动再切换分支。拉取出现冲突时，核对冲突双方的意图后再合并，不用强制覆盖解决不明改动。源码变动完成后，在没有进行中分析的情况下重启工作台，让后台服务加载新版本。

## 资料库不能直接双机同步写入

每台电脑的任务、历史和原件保存在各自本地。SQLite 数据库及其日志文件不能由两台正在运行的工作台通过云盘、共享目录或文件同步工具直接同时读写和覆盖。

可以让两台电脑分别分析，但它们产生的是两条独立历史，不能把数据库文件互相复制后称为自动合并。Git 分支只管理代码，不会合并研究数据库。

建议明确一台设备作为某阶段研究资料的主工作副本。需要将其状态转移到另一台电脑时，先让任务完成、停止服务，再使用项目的快照打包流程形成一致版本。接收端按下节恢复。原设备的历史继续保留，确认接收端正常后再安排下一阶段工作。

## 从私有 Release 恢复资料

完整交付由代码仓库及匹配版本的 Release 资料快照组成。快照中保留源码副本供追溯；日常源码更新仍走 Git，恢复工具只恢复清单中 `channel=runtime` 的资料和结果。

在另一台设备上：

1. 登录自己的 GitHub 账号，克隆私有仓库；安装 Python 3.12，按 README 创建虚拟环境及安装锁定依赖。
2. 在仓库的 Releases 页面下载对应版本完整 ZIP、SHA256 文件与文件清单。保留版本标签，使用与该次快照相匹配的代码。
3. 先核对下载文件的 SHA256，再在尚未开始导入或分析的新克隆目录执行校验。
4. 校验通过后恢复运行资料；为本机配置并检查模型登录环境，再启动工作台。
5. 查看历史任务、原件和导出，确认恢复内容及版本符合预期后，再开始新的分析。

可先用 PowerShell 计算 ZIP 的指纹，与 Release 发布的 SHA256 记录逐字核对：

```powershell
Get-FileHash -LiteralPath "D:\Downloads\workbench-full-snapshot-20261019.zip" -Algorithm SHA256
```

在项目根目录执行：

```powershell
.venv\Scripts\python.exe scripts\restore_runtime_snapshot.py "D:\Downloads\workbench-full-snapshot-20261019.zip" --project . --verify-only
.venv\Scripts\python.exe scripts\restore_runtime_snapshot.py "D:\Downloads\workbench-full-snapshot-20261019.zip" --project .
```

ZIP 内的 `snapshot-manifest.json` 逐项记录路径、字节数、SHA256 及类别。恢复时完全相同的文件跳过；现有内容不同则拒绝覆盖。这种拒绝通常表示接收目录已有自己的资料或版本不同，应先保留现有目录，在另一个新克隆目录恢复并核对两套历史。不要直接替换数据库、删除日志或绕过校验。

快照恢复后，服务进程、端口和 Windows 托管任务由本机启动器建立；不要照搬另一台电脑的进程编号、服务锁或虚拟环境路径。

## 更新和交接时保留哪些信息

交接时说明代码的提交或 Release 标签、资料快照名称与 SHA256、需要继续的任务编号，以及尚未完成的分析或复核范围。已完成任务的纠正会生成新修订，旧记录继续保留；原文、机构身份、日期和证据不因换设备而改写。

持续协作需要合并两台设备的研究历史时，应先设计专门的导入与冲突处理功能。目前按快照转移完整状态，不提供两份独立数据库的自动合并。

启动、服务恢复和源码更新见 [本地服务说明](local-service.md)；历史开发阶段的说明见 [开发历史](development-history.md)。文档中的示例路径需替换成本机实际路径。

