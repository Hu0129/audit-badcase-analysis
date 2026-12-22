# 源码定向定位

需要核对实现分支时使用；可查看获准的本地源码或明确的远端分支/提交。下述定位脚本只核对用户指定的本地源码目录，远端版本需先确认提交和文件对应关系。部署版本仍需要独立证据。

## 隐私、极端用语和简明处方

`source-locations.json` 记录各审核点已核实的相对文件路径、入口方法和日志文字锚点。`audit-source-index.json` 是一次本地源码快照，包含提交、文件哈希和物理行；不能直接把其中行号用于另一个版本。

```text
python <skill>/scripts/locate_audit_source.py --root <获准本地源码目录> --point privacy --baseline <skill>/references/audit-source-index.json --output <新诊断目录>/source-index.json
```

`--point` 支持 `privacy`、`extreme-language`、`concise-prescription`；维护整个映射时才使用 `all`。工具仅读取所选审核点列出的文件，不扫描全仓，也不加载配置中的凭证。

- `unchanged`：文件和定位规则哈希一致，可沿用锚点。
- `changed/indexed`：重新计算该文件的锚点行号，不沿用旧位置。
- `missing` 或 `missing_anchors` 非空：定位信息失效，在对应模块内用 `rg` 查类名/日志片段，核实后更新映射，不猜路径。
- 一个文字锚点多处出现时保留全部位置，`unique=false`；结合方法上下文确认。

先读取锚点附近方法，再按需追踪调用方、配置开关、过滤和输出转换。`deployment_revision_verified` 固定为 false，文件哈希只证明被核对的源码快照，不能确认线上部署。此索引不是完整调用图，也不替代业务规则。

## 声明类

沿用 `declaration-code-map.md` 和 `declaration-source-manifest.json` 中已核对的声明链路。先校验当前源码文件哈希，再使用方法位置；哈希变化则在声明模块重新定位。只加载本案需要的规则匹配、文本搜索、挂页或去重部分。
