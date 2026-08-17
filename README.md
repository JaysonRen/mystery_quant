# mystery_quant

面向 A 股量化选股研究的 Python 项目骨架。

当前仓库处于初始化阶段，已经建立 `src/mystery_quant` 源码布局、测试镜像目录、配置入口和通知/数据/策略等分层占位模块。业务实现按 `docs/architecture.md` 的演进路线逐步加入。

## 工具链

项目使用 `uv` 管理依赖和虚拟环境，使用 `ruff`、`mypy`、`pytest` 和 `pre-commit` 完成质量检查。

```text
uv sync
uv run ruff check .
uv run ruff format --check .
uv run mypy src
uv run pytest
```

`uv.lock` 会在安装 uv 并完成依赖解析后生成，当前初始化不伪造锁文件。

## 配置

- 非敏感配置：`config/settings.yaml`
- 敏感配置模板：`.env.example`
- 本地真实密钥：根目录 `.env`，永不提交
- 运行数据：`data/`
- 结果输出：`outputs/`
