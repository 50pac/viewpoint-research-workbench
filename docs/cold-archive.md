# 旧工作副本压缩归档

与当前运行和结果查询无关的旧工作副本，按用户要求默认保存为 ZIP，避免长期保留大量散文件。当前资料库、正式结果与修订、原件与证据、运行环境和 Git 主库仍在原位置。本工具不决定哪些目录已停用，也不自动删除原件。

## 操作顺序

1. 先确认没有相关运行任务，检查源码、配置及已保存结果中的文件引用。保留存在依赖或依赖关系不明确的路径；不能仅凭时间、大小或同名认定文件多余。
2. 在工作区外保存选择清单。`workspace_root` 是工作区绝对路径；`candidates` 中每个 `path` 可以是普通文件或目录；`protected_paths` 列出必须保留的路径。所有路径均用绝对路径，候选项之间不可重叠。工具拒绝链接、重解析点和硬链接源文件。
3. 创建压缩包。输出必须位于所选工作区的 `cold_archive/`；若位于 Git 库内，必须被 Git 忽略。工具以分块方式读取，不打开或修改旧 SQLite，不覆盖已有输出。
4. 创建过程逐文件核验 ZIP 内容、CRC、SHA256 与源文件稳定性，生成 `<压缩包名>.receipt.json`。ZIP 内含完整相对路径、空目录、修改时间、文件大小和校验值。不要只检查压缩包是否存在。
5. 执行恢复验证。恢复只接受明确指定的新目录或空目录，不覆盖文件；会还原文件内容、修改时间及原有只读属性。清单另存原 Windows 属性，不能据此宣称完整保留 NTFS 权限或所有扩展元数据。
6. 只有验证通过且依赖检查完成后，才可按同一清单单独移除源散文件。删除前再次检查绝对路径边界、物理文件标识、内容及链接状态；任何变化均停止处理并保留源文件。归档工具没有删除命令。
7. 检查财报、研报、综合分析，历史查询、证据定位、复核修订、导出与托管启动，保存检查回执。注明实际检查范围，不将离线回归或历史重放称为全新联网模型分析。

## 使用示例

在项目根目录执行，按实际路径替换参数：

```powershell
.\.venv\Scripts\python.exe -B scripts/archive_inactive_workspaces.py build --plan E:\archive-audit\plan.json --archive E:\workbench\cold_archive\old-copies.zip
.\.venv\Scripts\python.exe -B scripts/archive_inactive_workspaces.py verify --archive E:\workbench\cold_archive\old-copies.zip --plan E:\archive-audit\plan.json --check-sources
.\.venv\Scripts\python.exe -B scripts/archive_inactive_workspaces.py restore --archive E:\workbench\cold_archive\old-copies.zip --destination E:\restore-review --dry-run
.\.venv\Scripts\python.exe -B scripts/archive_inactive_workspaces.py restore --archive E:\workbench\cold_archive\old-copies.zip --destination E:\restore-review
```

清单示例：

```json
{
  "workspace_root": "E:/workbench",
  "candidates": [{"path": "E:/workbench/tmp/inactive-copy"}],
  "protected_paths": ["E:/workbench/data", "E:/workbench/outputs"]
}
```

源散文件移除后，`verify` 仍可独立验证 ZIP；此时不再使用 `--check-sources`，它要求源文件仍完整存在。恢复先在空目录进行检查，再决定是否需要恢复个别旧材料。压缩包与回执继续留在工作区，不能算作已删除内容。

工具和约定通过 Git 同步；本地旧副本归档不会自动上传到 GitHub，也不替代现有私有 Release 中正式运行资料的一致快照。
