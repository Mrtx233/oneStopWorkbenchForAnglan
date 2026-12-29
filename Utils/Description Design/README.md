# 商品描述编辑器（Description Design）

独立的 tkinter 桌面工具，在同一个界面里编辑两种商品描述文件，打开时按后缀自动识别：

- `.json`：V2 采集汇总 JSON（商品记录数组），编辑每条记录的 `body_html`；
- `.csv`：WooCommerce 商品 CSV，编辑描述列（默认 `Description`），且只允许 `Type` 为 `variable` / `simple` 的行参与编辑与批量处理。

对描述 HTML 做：**查看渲染、编辑源码、批量处理、规整另存**。与采集流程解耦，只读写你选择的文件。

基础编辑/预览只依赖 Python 标准库（`tkinter`、`json`、`csv`、`html.parser`）；**离线中文对照**是可选功能，需要 `ctranslate2` + `sentencepiece` 与本地英中模型（见下文「中文对照」）。

## 启动

以下命令从仓库根目录运行：

```powershell
python "Utils/Description Design/商品描述编辑器.py"
# 或使用项目虚拟环境的解释器：
.venv\Scripts\python.exe "Utils/Description Design/商品描述编辑器.py"
```

Windows 下也可直接双击 `商品描述编辑器.py`（需已关联 Python）。

## 界面

- **顶部工具栏**：`打开文件`（JSON / CSV）/ `保存修改` / `导出 JSON` 或 `导出 CSV`（打开后随格式变化）/ `描述列` 下拉（仅 CSV 可用）/ `匹配 [整句|关键词]` / `检查相同描述` / `批量新增` / `一键添加属性` / `浏览器预览`
- **左栏**：商品列表（ID / 标题 / 字数 / 修改标记），支持搜索与 `有描述` / `全部行` / `已修改` 过滤
- **中栏**：HTML 源码编辑区（加载时格式化换行缩进便于阅读，保存/导出时规整回紧凑单行）
- **右栏**：`渲染预览`（近似所见即所得）与 `中文对照`（离线英译中，点击译文定位源码）两个页签；精确效果用「浏览器预览」
- **状态栏**：当前标题、修改状态；顶部右侧显示文件统计，加载后文件标签带 `· JSON` / `· CSV`

快捷键：`Ctrl+S` 保存修改，`Alt+↑/↓` 切换商品。

## 两种文件约定

### JSON（V2 采集汇总）

JSON 顶层应为**商品记录数组**（对象列表），每条记录按字段取值：

| 字段 | 用途 |
|---|---|
| `body_html` | 商品描述（编辑对象）。缺失时按空字符串处理，编辑后写回该键 |
| `title` | 商品名称，列表显示与「一键添加属性」的 Name 行 |
| `md5` | 列表 ID 显示（取前 8 位）；缺失时回退到 `url` 末段 |
| `url`、`fennei` | 搜索匹配用 |
| `options` | 「一键添加属性」的属性来源 |

其它字段（`price`、`images`、`option_counts` 等）**原样保留**，导出时不会改动。

### CSV（WooCommerce 商品表）

- 顶层必须是带表头的 CSV；默认按 `Description`（也识别 `description` / `body_html` / `商品描述`）定位描述列，可通过顶部「描述列」下拉框手动切换。
- 名称列自动识别 `Name` / `title` / `商品名称`；ID 列自动识别 `ID` / `SKU` / `Handle` / `md5`，找不到时显示行号 `#N`；搜索匹配名称、ID、描述全文。
- **绝对规则**：WooCommerce 中只有 `Type` 为 `variable` 或 `simple` 的行才有 `Description`；`variation` 等其它类型描述继承自父商品，**不允许新增或编辑描述**。工具自动识别 `Type` 列并强制按该规则执行：批量新增、一键添加属性、检查相同描述/批量删除、导出规整、手动编辑均只作用于 `variable` / `simple` 行；非目标行源码区只读；若 CSV 缺少 `Type` 列，批量操作会被禁用以防误写。
- 读取支持 UTF-8（含/不含 BOM）与 GB18030；写出保持原文件的 BOM 与换行风格（CRLF / LF）。

## 功能说明

### 1. 检查相同描述 + 批量删除

在源码区选中文字，选择匹配方式后点「检查相同描述」，弹出命中清单（可勾选 / 全选 / 全不选），再点「批量删除选中」。扫描范围为全部目标记录：JSON 为全部记录，CSV 仅 `variable` / `simple` 行。

- **整句**（默认）：按选区覆盖的完整段落匹配，要求描述里存在纯文本完全相同的段；选中了多个 `<p>` 时，要求同时含全部这些段。
- **关键词**：用**实际选中的文字**作为关键词，凡纯文本包含该关键词的段落都命中（忽略大小写）；删除时删掉含该关键词的**整段**。适合同一句提示有多种措辞（如 `Model measures` / `l measures`）的场景。

匹配细节：

- 纯文本比对会剥标签、还原 HTML 实体、压缩空白，因此 `<p>x</p>` 与 `<p>x<br></p>`、`<p><span>x</span></p>` 视为同一段。
- 「段」指块级文本段：`p`、`li`、`h1`~`h6`、`blockquote`、`dt`、`dd`、`figcaption`、`pre`。**表格 `<table>` 不在段落匹配范围内**。
- 删除后对整条描述做一次 `normalize_html` 规整。

### 2. 批量新增

点「批量新增」弹窗输入内容：可以是 HTML 或纯文本。

- 纯文本自动包成 `<p>...</p>` 并压缩空白；HTML 输入先规整为紧凑单行
- 追加到商品**描述末尾**：JSON 全部记录；CSV 仅 `variable` / `simple` 行（`variation` 等跳过）
- 描述里已含该内容（纯文本比对，忽略标签写法差异）则跳过，不重复追加
- 追加后对整条描述再做一次规整

### 3. 一键添加属性

点「一键添加属性」，为商品生成属性列表，**插到描述最前面**：

```html
<ul><li>Name: 商品名</li><li>Color: Blue, Apricot, Pink, ...</li><li>Size: S, M, L, XL, ...</li></ul>
```

- JSON：`Name:` 取 `title`，属性来自 `options`（形如 `[{"Color": {"Blue": 图片URL, ...}}, {"Size": ["S", "M", ...]}]`：字典取键按原顺序作为值，列表直接作为值）；作用于全部记录。
- CSV：`Name:` 取 `Name` 列，属性来自 `Attribute N name` / `Attribute N value(s)` 列；只作用于 `variable` / `simple` 行；表头没有 WooCommerce 属性列时给出提示而不改动数据。
- 属性值规整为 `, ` 分隔；空属性名或空值跳过；名称/值做 HTML 转义。
- **不去重**：每次点击都会在最前面再插一份
- 输出块为规整后的紧凑单行

### 4. 保存与导出

- **保存修改**（`Ctrl+S`）：把当前源码区内容规整为紧凑单行写回内存中的描述，标记「已修改」，不直接写盘
- **导出文件**：另存为 `<原文件名>_edited_YYYYMMDD_HHMMSS.<原后缀>`，原文件不被修改
  - JSON：导出前对所有非空 `body_html` 统一 `normalize_html`；UTF-8（无 BOM）、`ensure_ascii=False`、`indent=2`，保持记录顺序与字段顺序
  - CSV：导出前只对 `variable` / `simple` 行的非空描述统一 `normalize_html`；由 Python 直接写文件，保持表头、行序、列数、BOM、换行风格与描述列以外的所有单元格
- 切换商品、打开新文件或退出时如有未保存修改会提示

### 5. 浏览器预览

把当前编辑区 HTML 生成临时 `.html` 文件并用系统浏览器打开，用于查看与浏览器完全一致的真实效果（含 `spz-accordion` 手风琴折叠行为、表格样式）；脚本与内联事件会在预览前被剥离。

### 6. 中文对照（离线英译中，只读）

用于快速看懂英文描述、定位对应源码。**翻译只显示在右侧，不写回 HTML，也不影响保存与导出。**

- 切到右栏「中文对照」页签后自动翻译当前商品（也可点「翻译当前描述 / 重新翻译」）；在后台线程用本地 CPU 模型推理，不卡界面。
- 译文按「渲染预览」的格式显示：标题层级、列表圆点与缩进、加粗、表格框线等结构保持不变，只把文本单元（`p`、`li`、`h1`~`h6`、`blockquote`、`dt`、`dd`、`figcaption`、`pre`，以及表格单元格）替换成中文；表格行按单元格分格翻译后重新对齐。
- **点击任意译文段落 / 列表项 / 表格行**：中间源码区会选中并滚动到对应的英文标签区间；源码被修改后点击仍会按段落文本重新定位，同时提示「源码已修改」。
- 内置术语表 `translation_glossary.json`（整句、字段名、常见取值、上下文取值四类精确匹配），命中时直接给出中文，例如 `Fit: Loose` → `版型：宽松`、`Sleeve Length: Long` → `袖长：长袖`；匹配不到才交给模型。
- 未命中术语的段落经模型翻译；编号/代码类短串不送模型并保留原文；模型异常或未翻译的段落以灰色显示原文，仍可点击定位。
- 结果按段缓存到 `translation_cache.json`（工具目录，不可写时退到 `%LOCALAPPDATA%\DescriptionEditor\`），重复段落与已翻过的商品基本瞬时显示。缓存可随时删除重建。

#### 环境与模型

```powershell
# 一次性安装两个轻量依赖（无需 PyTorch、无需联网运行）
.venv\Scripts\pip install ctranslate2 sentencepiece
```

模型目录：`Utils/Description Design/models/en-zh/`（需包含 `model/` 与 `sentencepiece.model`，约 81 MB）。来源为 Argos 语言包 `translate-en_zh-1_9.argosmodel`（OPUS-MT 英→中，经 CTranslate2 int8 量化；许可 CC-BY 4.0），解压时跳过不需要的 `stanza/` 目录即可。缺少模型或依赖时，中文对照页签会直接给出提示与所需命令，其它功能不受影响。

命令行验证（不启动界面、不修改文件）：

```powershell
.venv\Scripts\python.exe "Utils/Description Design/translate_probe.py" SKU20949406
```

#### 效果边界

模型定位是「能读、能定位」，不是精确对外译文：规格、运输、尺码、字段名一类结构化文案经术语表后基本可读；长营销句是直译，偶尔生硬或专有名词未翻译。翻译只作阅读辅助。

## 模块结构

| 文件 | 职责 |
|---|---|
| `商品描述编辑器.py` | 启动入口 |
| `description_editor.py` | 主界面与交互：列表 / 源码 / 预览、打开保存导出、批量删除、批量新增、一键属性 |
| `document.py` | 统一文档模型：`load_document` 按后缀分发；`JsonDocument` / `CsvDocument` 适配层（字段访问、类型规则、属性来源、统计、导出） |
| `csv_store.py` | CSV 读写层：BOM/换行检测、列定位、行序与列数保持、序列化 |
| `html_format.py` | `format_html` 多行格式化、`minify_html` 压回单行、`normalize_html` |
| `html_renderer.py` | 内置近似渲染器 `HtmlRenderer`（含 Unicode 框线表格）与浏览器预览文档 `build_browser_html` |
| `batch_delete.py` | 段落拆分、纯文本归一、整句/关键词匹配与删除 |
| `batch_insert.py` | 新增内容规范化、已含判断、末尾追加 |
| `product_attributes.py` | JSON `options` 与 CSV 属性列提取、属性列表块生成、前插 |
| `translator.py` | 离线翻译纯逻辑：带偏移的段落提取 `extract_units`、术语表 `Glossary`、本地模型封装 `LocalTranslator`、缓存与服务 `TranslationService` |
| `translation_glossary.json` | 可编辑的内置术语表（phrases / labels / terms / context_terms） |
| `translate_probe.py` | 命令行试翻脚本，复用 `translator.py` 验证译文与耗时 |
| `workbench_ui.py` | 深色主题色板与控件样式 |
| `icon.ico` / `icon.png` | 应用图标：exe 文件图标（多尺寸 ICO）与窗口标题栏图标（PNG） |

除 `description_editor.py` 与 `workbench_ui.py` 外，其余模块均为不依赖 tkinter 的纯逻辑，可单独调用或测试。

## 数据约定

- 写回的描述统一为**紧凑单行 HTML**（无换行/Tab 缩进）；`normalize_html` 对已经规范的单行 HTML 幂等（原样返回）。
- JSON 除 `body_html` 外不修改记录的任何字段，记录顺序保持不变；顶层必须是对象数组，若顶层是对象、数组为空或不是合法 JSON，会给出错误提示而不加载。
- CSV 只修改描述列的目标行，其余单元格逐格原样保留；缺少 `Type` 列时批量操作禁用，缺少描述列时提示手动选择。
- 导出前若当前行仍在编辑，会先自动保存到内存再导出。

## 打包为 exe

只依赖标准库与 tkinter，可直接用 PyInstaller 打成单文件 exe（已内嵌图标）：

```powershell
$dir = (Resolve-Path "Utils/Description Design").Path
..\..\.venv\Scripts\python.exe -m PyInstaller --noconfirm --clean --onefile --windowed `
  --icon "$dir\icon.ico" --add-data "$dir\icon.png;." `
  --name "DescriptionEditor" --distpath "$dir\dist" --workpath "$dir\build" --specpath "$dir\build" `
  "$dir\商品描述编辑器.py"
```

- `--onefile`：产出一个独立 exe；`--windowed`：不弹出黑色控制台窗口
- 构建产物在 `dist/DescriptionEditor.exe`（可重命名为中文名）；`build/` 是临时目录，可删除
- 重新打包前先关闭正在运行的 exe，否则写入会失败
- 若打包后启动异常，可先去掉 `--windowed` 再打一次，在控制台查看报错信息
- **带中文对照的打包**：术语表 `translation_glossary.json` 用 `--add-data "$dir\translation_glossary.json;."` 打进包；模型放在 exe 同级的 `models/en-zh/`（不必打进 exe，便于单独替换）；翻译依赖用 `--collect-all ctranslate2 --collect-all sentencepiece` 收集。缓存文件 `translation_cache.json` 会写在 exe 同级目录（不可写时退回 `%LOCALAPPDATA%\DescriptionEditor\`）。
