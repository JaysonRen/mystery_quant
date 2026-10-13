# 文档导航

先读[编码规范](coding-standard.md)和[当前架构](architecture.md)，项目用法见[项目 README](../README.md)。

| 目录 | 内容 | 阅读入口 |
| --- | --- | --- |
| platform/ | 数据层、数据集、模型合同与验收 | [平台文档](platform/README.md) |
| guides/ | 环境迁移与操作指南 | [使用指南](guides/README.md) |
| research/surge/ | surge V2 与新精度政策研究 | [surge 研究](research/surge/README.md) |
| archive/ | 历史实验、拒绝结果与运行文字原件 | [实验知识索引](archive/README.md) |

当前新精度政策研究已完成 audit/build/study，study 保存产物验收通过，无合格候选；正式 study 只读复核已通过，freeze 已发布 no_candidate / insufficient_evidence，本轮停止，最终段未运行。状态和执行边界以[独立研究合同](research/surge/precision/surge-precision-research-contract-20261007.md)为准。

新增文档按主题进入对应目录，并更新该目录索引。顶层保留本导航、编码规范和当前架构；已停止实验说明当时的事实，不自动成为当前开发合同。本地研究产物和证据仍位于 outputs/，不随 Git 分发。
