# 将项目迁移到另一台电脑

先看[实验及清理归档](archive/experiment-consolidation-20260924.md)。Git 仓库只包含源码、配置模板和 `uv.lock`；活动库、凭据、输出和缓存不在 Git 内。若仅移植代码与离线测试，无需复制历史数据库或 `outputs/`。若要继续原有预测/研究，应单独传输所需本地产物，不要以空目录当作已有模型。

## 旧电脑：明确保留什么

1. 保存 Git 工作树中剩余的**未提交**修改和未跟踪文档；单纯在新电脑 clone 远端不会带走本地内容。模型模块的自适应 CSV 读取改动随本次代码交付进入 Git；三个 `docs/tmp-*` 审计文档仍未跟踪，不随远端仓库迁移。
2. 停止平台任务、Python 和任何 DuckDB 连接后，在可信的项目外位置备份并校验 `data/market.duckdb`（本机检查大小 `4,374,409,216` 字节）；保留已有仓库外备份。不要在数据库运行时直接复制单个数据库文件并假定它包含 WAL 的全部提交。无法确认已停机时，先使用项目的数据备份命令，并以备份校验结果为准。
3. `.env` 仅在可信的离线/加密渠道单独转移；不要放进 Git、打包的研究产物或迁移记录。新电脑按 `.env.example` 和实际授权重新设置也可以；不要把旧机密明文发到公开网盘。
4. 若要保持平台预测能力，至少成套保留 `outputs/datasets/limit_up/{history.csv,daily.csv,state.json}`、`outputs/models/limit_up/current.json` **及指向的** `runs/<run_id>/` 权重和元数据。当前指针在本机指向 `20260914T154412793957Z-4ef1af0de5c8`，但搬运前再次读取实际指针；`cache/` 是加速项，不是权重。冻结观察还需完整复制 `outputs/research/model_observations/`。
5. 若要保留 swing 旧规则和 Round2 研究的复核能力，整体保留 `outputs/short_swing/`（本机约 20.21 GiB），尤其两代数据集 generation、`research/`、`audits/`、`models/` 和各级指针。归档只保留结论，不能代替 CSV/逐笔原件。若只需读结论而不重演，可只搬运 Git 中的 `docs/archive/`，并明确不再具备逐笔核验能力。
6. 其它 `outputs/` 下的独立研究或历史预测按自己的用途选择；`outputs/models/limit_up/cache/` 除已记录的残留临时目录外本次没有清理，迁移时可不带缓存，但首次重建会耗时且不能替代源数据库/数据集。

本次验收副本和残留缓存已移到旧电脑的 `D:\Project\mystery_quant-cleanup-20260924\`，不在项目目录内，也不应打包迁移。它们仍占用旧电脑磁盘空间；如需回收，请先对照归档清单由人工确认后删除。

## 新电脑：安装与核验

使用兼容的 Python 3.11+、uv，以及可运行 DuckDB/LightGBM 的系统。复制或 clone 项目后，在根目录安装依赖：

```powershell
uv sync --frozen --extra dev
uv run --no-sync mystery-quant --help
```

根据 `config/settings.yaml` 检查相对路径与新电脑的目录，恢复 `.env`、数据文件与各指针关联目录；不要将旧电脑的绝对盘符写进配置/报告。对转移前后重要的数据库副本、模型权重及指针文件分别使用 `Get-FileHash -Algorithm SHA256 <path>` 比对。恢复后执行：

```powershell
uv run --no-sync mystery-quant data check-readiness
```

`check-readiness` 是本地只读状态检查，不代表供应商联网成功、所有数据分区齐全或策略已批准。

最后按需运行离线 `uv run --no-sync pytest`；正式同步、全历史 `swing build` 和模型训练都是另行显式启动的长任务，不属于迁移自检。不要迁移 `.venv`、Python 缓存或旧机器的临时分块 CSV；在新机重新安装依赖和生成缓存。迁移后的历史数据截止日、模型兼容性和研究许可要分别核验，不能仅凭文件存在判断。
