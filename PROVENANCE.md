# Provenance

本仓库是提交用冻结包的公开镜像，内容可直接对照验收。

| 项 | 值 |
| :-- | :-- |
| 冻结包文件名 | `01_research-data-cleaning_v0.7.1.zip` |
| 冻结包字节 | 186737 |
| 冻结包 SHA256 | `CD245CF264631CBD5416B03C7E9BB081C327183D18CB1ED13C3918EDC1EC0175` |
| 包内文件数 | 50 |
| 包内合计字节 | 527281 |
| 对应 tag | `v0.7.1` |
| 前序 tag | `v0.7`（保留，不删除） |

ZIP 内有一层目录 `01_research-data-cleaning/`，仓库根目录存放的是该目录下的内容，因此仓库根即等于 ZIP 内层的相对路径。

除本文件外，仓库内容与冻结包一致。入库时关闭了 `core.autocrlf`，未发生换行符转换；如需逐字节核验，请用 `git cat-file blob` 读取 tag 内对象，不要用工作区检出文件比对。

文件数对账：仓库根 `main` 为 **51** 个文件，等于冻结包内 **50** 个加本文件 `PROVENANCE.md`；`v0.7.1` tag 树为 **50** 个，与 ZIP 内层逐一对应。评审按 tag 数，不按 main 数。

## v0.7.1 改了什么

相对 `v0.7`：新增 `GITHUB_URL.txt`，修改 `SUBMISSION.md`、`compliance.json`，其余 47 个文件字节不变，脚本零改动。

`GITHUB_URL.txt` 是题面必需件（原文：“请在提交目录根路径放置 `GITHUB_URL.txt`，第一行写 GitHub 链接。如需指定作品文件，可在第二行写本次提交目录中的相对文件路径。”），`v0.7` 缺该文件属漏件。文件两行内容：

    https://github.com/liang-92/research-data-cleaning
    SKILL.md

`SUBMISSION.md` 同步订正了过时计数：45 项 → 48 项，3531 键 → 3540 键，35 文件 / 251KB → 50 文件 / 527KB。

## 版本规则

- `v0.7.1`：首提冻结版，补齐题面必需的 `GITHUB_URL.txt` 并订正文档计数。
- `v0.7`：`GITHUB_URL.txt` 补入前的版本（186370 B，49 文件），保留备查。
- `v0.6`：`value_display` 回填之前的版本（525326 B），仅内部留档，未发布。
- `v0.8`：计划中，仅做单位失败码拆分（`unit_not_parsed` 与 `unit_basis_unconvertible`），不改变 v0.7.1 的任何行为。

提交后到分数回来前，冻结包不改名、不覆盖、不重打包。后续版本另开 tag，不在 `v0.7.1` 上修改。

## 自检入口

    python selftest/build_mock_cases.py
    python selftest/run_selftest.py

    python scripts/compliance_check.py --root .

## 边界

平台真实 `case.json` 尚未取得，本仓库所有平台契约证据均来自合成夹具与公开 manifest 字段；真实输入到位后需按实际契约重跑，这一点不因仓库公开而改变。