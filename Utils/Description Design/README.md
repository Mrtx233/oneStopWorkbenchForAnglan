# 商品描述编辑器（Description Design）

独立的 tkinter 桌面工具，专门编辑 WooCommerce 商品 CSV 的 `Description` 列：**查看渲染、编辑源码、批量处理、规整导出**。与采集流程无关，不读写项目的 JSON/其他模块。

只依赖 Python 标准库（`tkinter`、`csv`、`html.parser`），无需安装第三方包。

## 启动

以下命令从仓库根目录运行：

```powershell
python "Utils/Description Design/description_gui.py"
# 或使用项目虚拟环境的解释器：
.venv\Scripts\python.exe "Utils/Description Design/description_gui.py"
```

Windows 下也可直接双击 `description_gui.py`（需已关联 Python）。

## 界面

- **顶部工具栏**：`打开 CSV` / `保存修改` / `导出 CSV` / `匹配 [整句|关键词]` / `检查相同描述` / `批量新增` / `一键添加属性` / `浏览器预览`
- **左栏**：商品列表，支持搜索与 `有描述` / `全部行` / `已修改` 过滤
- **中栏**：HTML 源码编辑区（加载时格式化换行缩进便于阅读，保存/导出时规整回紧凑单行）
- **右栏**：近似所见即所得渲染预览；精确效果用「浏览器预览」
- **状态栏**：当前 SKU、修改状态；状态提示与统计

快捷键：`Ctrl+S` 保存修改，`Alt+↑/↓` 切换商品。

## 打开 CSV 的列要求

- 必需列：`Description`（列名大小写不敏感匹配）
- 可选列（缺省有兼容回退）：
  - `SKU`、`Name`：列表显示与一键属性使用；找不到时回退到第 0 / 1 列
  - `Type`：批量操作只处理 `variable` / `simple`；无该列时退回扫描全部行
  - `Attribute N name` / `Attribute N value(s)`：一键添加属性使用；支持多组、乱序，缺少 value 列的组跳过

## 功能说明

### 1. 检查相同描述 + 批量删除

在源码区选中文字，选择匹配方式后点「检查相同描述」，弹出命中清单（可勾选 / 全选 / 全不选），再点「批量删除选中」。

- **整句**（默认）：按选区覆盖的完整段落匹配，要求描述里存在纯文本完全相同的段；选中了多个 `<p>` 时，要求商品同时含全部这些段。
- **关键词**：用**实际选中的文字**作为关键词，凡纯文本包含该关键词的段落都命中（忽略大小写）；删除时删掉含该关键词的**整段**。适合同一句提示有多种措辞（如 `Model measures` / `l measures`）的场景。

匹配细节：

- 纯文本比对会剥标签、还原 HTML 实体、压缩空白，因此 `<p>x</p>` 与 `<p>x<br></p>`、`<p><span>x</span></p>` 视为同一段。
- 只统计 `variable` / `simple` 类型（见上）；`variation` 等不参与。
- 「段」指块级文本段：`p`、`li`、`h1`~`h6`、`blockquote`、`dt`、`dd`、`figcaption`、`pre`。**表格 `<table>` 不在段落匹配范围内**。
- 删除后对整条描述做一次 `normalize_html` 规整。

### 2. 批量新增

点「批量新增」弹窗输入内容：可以是 HTML 或纯文本。

- 纯文本自动包成 `<p>...</p>` 并压缩空白；HTML 输入先规整为紧凑单行
- 追加到全部 `variable` / `simple` 商品**描述末尾**
- 描述里已含该内容（纯文本比对，忽略标签写法差异）则跳过，不重复追加
- 追加后对整条描述再做一次规整

### 3. 一键添加属性

点「一键添加属性」，为全部 `variable` / `simple` 商品按其自身数据生成属性列表，**插到描述最前面**：

```html
<ul><li>Name: 商品名</li><li>Color: Blue, Pink, White, Black, Yellow</li><li>Size: S, M, L, XL</li></ul>
```

- 取 `Name` 列作为 `Name: ...`；按 `Attribute N name` / `Attribute N value(s)` 依次生成条目
- 属性值 `Blue,Pink,...` 自动规整为 `Blue, Pink, ...`；空属性名或空值跳过；名称/值做 HTML 转义
- **不去重**：每次点击都会在最前面再插一份
- 输出块为规整后的紧凑单行

### 4. 保存与导出

- **保存修改**（`Ctrl+S`）：把当前源码区内容规整为紧凑单行写回内存，标记「已修改」，不直接写盘
- **导出 CSV**：另存为 `<原文件名>_edited_YYYYMMDD_HHMMSS.csv`；导出前对所有非空描述统一 `normalize_html`
- 导出格式：`utf-8-sig`（带 BOM，WooCommerce/Excel 兼容），`\r\n` 换行，保持原表头、列数、行序，仅改动 `Description` 列，原文件不被修改
- 切换商品、打开新文件或退出时如有未保存修改会提示

### 5. 浏览器预览

把当前编辑区 HTML 生成临时 `.html` 文件并用系统浏览器打开，用于查看与浏览器完全一致的真实效果。

## 模块结构

| 文件 | 职责 |
|---|---|
| `description_gui.py` | 启动入口 |
| `description_editor.py` | 主界面与交互：列表/源码/预览、打开保存导出、批量删除、批量新增、一键属性 |
| `html_format.py` | `format_html` 多行格式化、`minify_html` 压回单行、`normalize_html`（= minify(format) 统一规整） |
| `html_renderer.py` | 内置近似渲染器 `HtmlRenderer` 与浏览器预览文档 `build_browser_html` |
| `batch_delete.py` | 段落拆分、纯文本归一、整句/关键词匹配与删除、目标类型判定 |
| `batch_insert.py` | 新增内容规范化、已含判断、末尾追加 |
| `product_attributes.py` | 属性列识别、属性列表块生成、前插 |
| `workbench_ui.py` | 深色主题色板与控件样式 |

`batch_delete.py`、`batch_insert.py`、`product_attributes.py`、`html_format.py` 均为不依赖 tkinter 的纯函数模块，便于单独调用或测试。

## 数据约定

- WooCommerce 中只有 `variable` / `simple` 类型自带描述；`variation` 描述继承父商品，CSV 里通常为空。这也是批量操作只统计这两类的原因。
- 写回 CSV 的描述统一为**紧凑单行 HTML**（无换行/Tab 缩进）；`normalize_html` 对已经规范的单行 HTML 幂等（原样返回）。
- 描述长度上限通过 `csv.field_size_limit(10*1024*1024)` 放宽，避免大描述被截断。
