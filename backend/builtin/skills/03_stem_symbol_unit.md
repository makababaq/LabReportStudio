---
id: stem-symbol-unit
name: 理工科符号与公式规范
category: formatting
stage: [generate, refine]
default_enabled: true
priority: 30
description: 统一 LaTeX 数学语法、物理量斜体/单位正体、有效数字位数及公式排版格式。
---

## 排版与书写细则
1. 行内符号/公式用 `$ ... $`，核心推导用独立行间公式 `$$ ... $$` 并紧接“式中……”解释符号。
2. 变量斜体（`$U$`、`$f_c$`），单位用 `\mathrm{...}` 正体且与数值间加窄空格 `\,`（`$5.0\,\mathrm{V}$`）。
3. 数学算子与说明性下标正体（`$\mathrm{d}t$`、`$U_{\mathrm{out}}$`），变量索引下标斜体（`$x_i$`）。
4. 最终结果按仪器精度修约（3～4 位有效数字），禁止照搬计算器冗长小数。
