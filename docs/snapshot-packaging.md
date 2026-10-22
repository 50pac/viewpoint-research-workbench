# 完整资料快照的顺序备份模式

`scripts/package_github_snapshot.py` 默认沿用原来的打包流程。磁盘空间紧张时，可显式增加 `--sequential-sqlite-backups`：所有资料仍进入同一份完整快照，SQLite 数据库按初始主文件与 WAL 大小之和从大到小处理，同大小按路径排序。每个一致备份通过逻辑记录、凭据检查以及 ZIP 成员的大小、SHA256、CRC 核验后，才删除本次独占的临时副本，再处理下一个数据库。原件、数据库源文件及旧快照不删除。

先等待全部分析和导入结束、停止服务，并完成当前材料清单的空间核算。此脚本不负责停止或重启服务。使用一个尚未占用的发布目录，例如：

```powershell
.venv\Scripts\python.exe scripts\package_github_snapshot.py --output outputs\github-release-20261022\workbench-runtime.zip --sequential-sqlite-backups --sqlite-temp-memory-mib 512 --manifest-limit-mib 32 --volume-size-mib 64 --volume-manifest-only
```

顺序模式固定采用 SQLite 内存排序和 512 MiB 堆上限，清单上限不超过 32 MiB。该堆上限影响整个 SQLite 进程，必须以独立命令运行，不嵌入正在运行的工作台。它不代表整个 Python 进程的内存上限，也不能代替磁盘空间核算。启用分卷时必须使用 `--volume-manifest-only`，只生成已核验的分卷范围清单，避免另外保存全部分卷副本。

最终仍会重新打开完整 ZIP，核验全部成员、内外清单及原始资料的初末指纹。核验失败不发布正式 ZIP 或成功回执，保留失败的 `.partial` 和当时的临时备份供排查。发布阶段发生异常时，仅在本次新文件的身份及指纹仍匹配时将其退回 `.partial`；不能证明归属就保留文件并明确报错，不覆盖旧发布清单。空间不足或失败后先核对原因，不通过跳过资料、删除原件或绕过核验重试。
