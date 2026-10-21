# 完整运行快照分卷

完整 ZIP 是本地保存和恢复使用的文件。GitHub Release 的大小限制适用于每个上传附件，不应把多卷组合后的总大小误当作单个附件大小。

默认打包仍检查单个 ZIP 小于 2 GiB。需要发布更大的完整项目时，先等分析和导入任务结束，按项目约定取得一致快照，然后显式使用分卷模式：

```powershell
.venv/Scripts/python.exe -X utf8 scripts/package_github_snapshot.py --output outputs/github-release-20261021/workbench-runtime.zip --volume-size-mib 64
```

输出目录应使用项目已排除的 `outputs/github-release-YYYYMMDD` 或 `outputs/github-slim-YYYYMMDD` 格式，避免把旧交接包再次装入新包。新快照使用尚不存在的 ZIP 文件名，不覆盖以前的快照。

分卷模式保留原来的凭证扫描、SQLite 一致备份、逐文件清单、源文件变动检查和 ZIP 校验。它额外生成：

- 完整本地 ZIP，以及原有的 `snapshot-manifest.json`、`SHA256SUMS.txt`、`build-receipt.json`。
- 每个不超过设定容量的 `.zip.part01`、`.zip.part02` 等分卷，每卷必须严格小于 2 GiB。
- `snapshot-volumes.json`，记录各卷和完整 ZIP 的字节数与 SHA256。
- 可单独分发的 `assemble_snapshot.py`。

发布时上传所有分卷及上述元数据、重组脚本和对应验收回执；完整 ZIP 超过单附件限制时不直接上传。现有发布流程仍须核对私有库、源码提交及远端每个附件的大小和 SHA256。打包成功不能代替远端上传核验。

另一台设备把全部分卷、`snapshot-volumes.json` 和 `assemble_snapshot.py` 下载到同一文件夹，再运行：

```powershell
python assemble_snapshot.py
```

重组脚本逐卷检查字节数和 SHA256，随后检查完整 ZIP 的 SHA256 与 CRC。缺卷、损坏、重复/乱序清单、越界文件名和已有不同 ZIP 均会阻止重组。重组成功后，继续使用项目的 `scripts/restore_runtime_snapshot.py` 核验并恢复资料；不要用快照覆盖较新的 Git 源码，也不要覆盖另一台设备已经独立写入的数据库。

重复准备同一个快照时只复用指纹一致的已有分卷。遇到不同文件会停止并保留现场，不自动覆盖或删除。
