# Provenance

本仓库是提交用冻结包的公开镜像，内容可直接对照验收。

| 项 | 值 |
| :-- | :-- |
| 冻结包文件名 | `01_research-data-cleaning_v0.7.zip` |
| 冻结包字节 | 186370 |
| 冻结包 SHA256 | `913A2379BBC89B73DE6304620A0162EFA2BD46F5BB15F2D5FF30198EE5EEA9E3` |
| 包内文件数 | 49 |
| 包内合计字节 | 526901 |
| 对应 tag | `v0.7` |

ZIP 内有一层目录 `01_research-data-cleaning/`，仓库根目录存放的是该目录下的内容，因此仓库根即等于 ZIP 内层的相对路径。

除本文件外，仓库内容与冻结包一致。入库时关闭了 `core.autocrlf`，未发生换行符转换；如需逐字节核验，请用 `git cat-file blob` 读取 tag 内对象，不要用工作区检出文件比对。

## 版本规则

- `v0.7`：首提冻结版，`value_display` 已回填（单位未识别时 `value` 留空、`value_display` 写原文与未换算原因）。
- `v0.6`：`value_display` 回填之前的版本（526901 之前的 525326 字节），仅内部留档，未发布。
- `v0.8`：计划中，仅做单位失败码拆分（`unit_not_parsed` 与 `unit_basis_unconvertible`），不改变 v0.7 的任何行为。

提交后到分数回来前，冻结包不改名、不覆盖、不重打包。后续版本另开 tag，不在 `v0.7` 上修改。

## 自检入口

    python selftest/build_mock_cases.py
    python selftest/run_selftest.py

    python scripts/compliance_check.py --root .

## 边界

平台真实 `case.json` 尚未取得，本仓库所有平台契约证据均来自合成夹具与公开 manifest 字段；真实输入到位后需按实际契约重跑，这一点不因仓库公开而改变。