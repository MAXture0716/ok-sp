# 增量检查交接

- 入口见[代码编写规范](../../docs/coding-standards.md)。开发依赖单独锁定在 `tools/requirements-ruff.txt`，与游戏依赖分开。
- `tools/ruff_changed.py` 读取 Git 对象，Ruff 根据完整文件分析，脚本按诊断起始行筛选。CI 以实际合并提交的第一父提交为基准。
- 本地用 Git 临时仓库、深度 2 的合并检出和真实 Ruff 验证了文档跳过、旧问题不拦截、新问题定位。Windows 分组和增量检查 12 项通过。
- 只涉及开发与 CI。未运行游戏，未变更玩法或发布配置。合入后新开或更新的 PR 才会使用这项检查。
