# 商品描述编辑器（CSV 版）

独立的 tkinter 桌面工具，用于读取商品 CSV，对描述列（默认 `Description`）做：**查看渲染、编辑源码、批量处理、规整写回 CSV**。与 `Utils/Description Design`（JSON 版）完全独立，不互相引用代码或模块；两者可各自维护、打包。

仅依赖 Python 标准库（`tkinter`、`csv`、`json` 之外的 `html.parser` 等），无需安装第三方包。

## 启动

从仓库根目录运行：

```powershell
python "Utils/Description Design Csv/description_gui.py"
# 或使用项目虚拟环境的解释器（Windows 需带 tkinter）：
.venv\Scripts\python.exe "Utils/Description Design Csv/description_gui.py"
```

Windows 下也可直接双击 `description_gui.py`（需已关联 Python）。

## 界面

- **顶部工具栏**：`打开 CSV` / `保存修改` / `导出 CSV` / `描述列` 下拉 / `匹配 [整句|关键词]` / `检查相同描述` / `批量新增` / `一键添加属性` / `浏览器预览`
- **左栏**：商品行列表（ID / 标题 / 字数 / 修改标记），支持搜索（名称、ID、描述全文）与 `有描述` / `全部行` / `已修改` 过滤
- **中栏**：HTML 源码编辑区（可编辑；载入时格式化换行缩进，保存/导出时压回紧凑单行）
- **右栏**：近似所见即所得渲染预览；精确效果用「浏览器预览」
- **状态栏**：当前标题、修改状态与统计

快捷键：`Ctrl+S` 保存修改，`Alt+↑/↓` 切换商品。

## CSV 约定

- 顶层必须是带表头的 CSV；默认按 `Description`（也识别 `description` / `body_html` / `商品描述`）定位描述列，可通过顶部「描述列」下拉框手动切换。
- 名称列自动识别 `Name` / `title` / `商品名称`；ID 列自动识别 `ID` / `SKU` / `Handle` / `md5`，找不到时显示行号 `#N`。
- **绝对规则**：WooCommerce 中只有 `Type` 为 `variable` 或 `simple` 的行才有 `Description`；`variation` 等其它类型描述继承自父商品，**不允许新增或编辑描述**。工具自动识别 `Type` 列并强制按该规则执行：批量新增、一键添加属性、检查相同描述/批量删除、导出规整、手动编辑均只作用于 `variable` / `simple` 行；非目标行源码区只读；若 CSV 缺少 `Type` 列，批量操作会被禁用以防误写。
- 读取支持 UTF-8（含/不含 BOM）与 GB18030；写出保持原文件的 BOM 与换行风格（CRLF / LF）。
- 导出另存为 `<原文件名>_edited_YYYYMMDD_HHMMSS.csv`，**原文件不被修改**；表头、行序、列数以及描述列以外的所有单元格逐格原样保留。
- 写回描述列的 `body_html` 统一为紧凑单行 HTML；`normalize_html` 对规范单行 HTML 幂等。

## 功能说明

### 1. 检查相同描述 + 批量删除

在源码区选中文字，选择匹配方式后点「检查相同描述」，只扫描 `variable` / `simple` 行，弹出可勾选的命中清单（全选 / 全不选），再点「批量删除选中」。

- **整句**（默认）：按选区覆盖的完整段落匹配，要求描述里存在纯文本完全相同的段；选中多个 `<p>` 时要求同时含全部这些段。
- **关键词**：用实际选中的文字作关键词，凡纯文本包含该关键词的段落命中（忽略大小写），删除时删掉含该关键词的整段。
- 纯文本比对会剥标签、还原 HTML 实体、压缩空白，因此 `<p>x</p>` 与 `<p>x<br></p>`、`<p><span>x</span></p>` 视为同一段。
- 「段」指块级文本段：`p`、`li`、`h1`~`h6`、`blockquote`、`dt`、`dd`、`figcaption`、`pre`；`<table>` 不在段落匹配范围内。
- 删除后对整条描述做一次 `normalize_html` 规整。

### 2. 批量新增

弹窗输入 HTML 或纯文本：纯文本自动包成 `<p>...</p>` 并压缩空白；HTML 先规整为紧凑单行。**仅追加到 `Type` 为 `variable` / `simple` 的商品描述末尾**（`variation` 等其它类型一律跳过，不会新增 Description），已含该内容（按纯文本比对）则跳过，避免重复。

### 3. 一键添加属性

从 CSV 的 `Name` 列与 `Attribute N name` / `Attribute N value(s)` 列生成属性列表，**只插到 `variable` / `simple` 行描述最前面**：

```html
<ul><li>Name: 商品名</li><li>Color: Blue, Apricot, Pink, ...</li><li>Size: S, M, L, XL</li></ul>
```

- 属性值规整为 `, ` 分隔；空属性名或空值跳过；名称/值做 HTML 转义。
- **不去重**：每次点击都会在最前面再插一份。
- 若表头没有 WooCommerce 属性列，会给出提示而不改动数据。

### 4. 保存与导出

- **保存修改**（`Ctrl+S`）：把当前源码区内容规整为紧凑单行写回内存行的描述列，标记「已修改」，不直接写盘。
- **导出 CSV**：另存为新文件；导出前只对 `variable` / `simple` 行的非空描述统一 `normalize_html`，由 Python 直接写文件（保留 BOM、换行风格与全部其它列）。
- 切换行、打开新文件或退出时如有未保存修改会提示。

### 5. 浏览器预览

把当前编辑区 HTML 生成临时 `.html` 文档并用系统浏览器打开，查看与浏览器完全一致的真实效果（含 `spz-accordion` 手风琴折叠行为、表格样式）；脚本与内联事件会在预览前被剥离。

## 模块结构

| 文件 | 职责 |
|---|---|
| `description_gui.py` | 启动入口 |
| `description_editor.py` | 主界面与交互：行列表 / 源码 / 预览、打开保存导出、批量删除、批量新增、一键属性 |
| `csv_store.py` | CSV 读写层：BOM/换行检测、列定位、行序与列数保持、序列化 |
| `html_format.py` | `format_html` 多行格式化、`minify_html` 压回单行、`normalize_html` |
| `html_renderer.py` | 内置近似渲染器 `HtmlRenderer`（含 Unicode 框线表格）与浏览器预览文档 `build_browser_html` |
| `batch_delete.py` | 段落拆分、纯文本归一、整句/关键词匹配与删除 |
| `batch_insert.py` | 新增内容规范化、已含判断、末尾追加 |
| `product_attributes.py` | CSV 属性列提取、`Name`+属性列表块生成、前插 |
| `theme.py` | 深色主题色板与 Tk 控件样式 |
| `icon.ico` / `icon.png` | 应用图标：exe 文件图标（多尺寸 ICO）与窗口标题栏图标（PNG） |

除 `description_editor.py` 与 `theme.py` 外，其余模块均为不依赖 tkinter 的纯逻辑，可单独调用或测试。

## 打包为 exe

只依赖标准库与 tkinter，可直接用 PyInstaller 打成单文件 exe（已内嵌图标）：

```powershell
$dir = (Resolve-Path "Utils/Description Design Csv").Path
..\..\.venv\Scripts\python.exe -m PyInstaller --noconfirm --clean --onefile --windowed `
  --icon "$dir\icon.ico" --add-data "$dir\icon.png;." `
  --name "DescriptionEditorCsv" --distpath "$dir\dist" --workpath "$dir\build" --specpath "$dir\build" `
  "$dir\description_gui.py"
```

产物为 `dist/DescriptionEditorCsv.exe`（双击运行，无需安装 Python）。`icon.ico` 由项目根目录的 `e6a812b4-2ed4-436c-837a-6774f2ef731a.png` 转换生成，含 16~256px 多尺寸；`icon.png`（128×128）随 exe 打包并用于窗口标题栏。
