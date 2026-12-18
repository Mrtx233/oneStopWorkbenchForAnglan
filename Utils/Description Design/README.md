# 商品描述编辑器（Description Design）

独立的 tkinter 桌面工具，读取 V2 采集汇总 JSON（商品记录数组），对每条记录的 `body_html` 做：**查看渲染、编辑源码、批量处理、规整导出**。与采集流程解耦，只读写你选择的 JSON 文件。

只依赖 Python 标准库（`tkinter`、`json`、`html.parser`），无需安装第三方包。

## 启动

以下命令从仓库根目录运行：

```powershell
python "Utils/Description Design/description_gui.py"
# 或使用项目虚拟环境的解释器：
.venv\Scripts\python.exe "Utils/Description Design/description_gui.py"
```

Windows 下也可直接双击 `description_gui.py`（需已关联 Python）。

## 界面

- **顶部工具栏**：`打开 JSON` / `保存修改` / `导出 JSON` / `匹配 [整句|关键词]` / `检查相同描述` / `批量新增` / `一键添加属性` / `浏览器预览`
- **左栏**：商品列表（ID / 标题 / 字数 / 修改标记），支持搜索与 `有描述` / `全部行` / `已修改` 过滤
- **中栏**：HTML 源码编辑区（加载时格式化换行缩进便于阅读，保存/导出时规整回紧凑单行）
- **右栏**：近似所见即所得渲染预览；精确效果用「浏览器预览」
- **状态栏**：当前标题、修改状态；状态提示与统计

快捷键：`Ctrl+S` 保存修改，`Alt+↑/↓` 切换商品。

## 打开的 JSON 结构

JSON 顶层应为**商品记录数组**（对象列表），每条记录按字段取值：

| 字段 | 用途 |
|---|---|
| `body_html` | 商品描述（编辑对象）。缺失时按空字符串处理，编辑后写回该键 |
| `title` | 商品名称，列表显示与「一键添加属性」的 Name 行 |
| `md5` | 列表 ID 显示（取前 8 位）；缺失时回退到 `url` 末段 |
| `url`、`fennei` | 搜索匹配用 |
| `options` | 「一键添加属性」的属性来源 |

其它字段（`price`、`images`、`option_counts` 等）**原样保留**，导出时不会改动。示例：`Anglan_Crawler_Data/A202613/aaa.co测试/Json/Data Analysis/cozygracy.com.json`。

## 功能说明

### 1. 检查相同描述 + 批量删除

在源码区选中文字，选择匹配方式后点「检查相同描述」，弹出命中清单（可勾选 / 全选 / 全不选），再点「批量删除选中」。

- **整句**（默认）：按选区覆盖的完整段落匹配，要求描述里存在纯文本完全相同的段；选中了多个 `<p>` 时，要求商品同时含全部这些段。
- **关键词**：用**实际选中的文字**作为关键词，凡纯文本包含该关键词的段落都命中（忽略大小写）；删除时删掉含该关键词的**整段**。适合同一句提示有多种措辞（如 `Model measures` / `l measures`）的场景。

匹配细节：

- 纯文本比对会剥标签、还原 HTML 实体、压缩空白，因此 `<p>x</p>` 与 `<p>x<br></p>`、`<p><span>x</span></p>` 视为同一段。
- 扫描对象为 JSON 中的全部商品记录。
- 「段」指块级文本段：`p`、`li`、`h1`~`h6`、`blockquote`、`dt`、`dd`、`figcaption`、`pre`。**表格 `<table>` 不在段落匹配范围内**。
- 删除后对整条描述做一次 `normalize_html` 规整。

### 2. 批量新增

点「批量新增」弹窗输入内容：可以是 HTML 或纯文本。

- 纯文本自动包成 `<p>...</p>` 并压缩空白；HTML 输入先规整为紧凑单行
- 追加到全部商品**描述末尾**
- 描述里已含该内容（纯文本比对，忽略标签写法差异）则跳过，不重复追加
- 追加后对整条描述再做一次规整

### 3. 一键添加属性

点「一键添加属性」，为全部商品按其 `title` 与 `options` 生成属性列表，**插到描述最前面**：

```html
<ul><li>Name: 商品名</li><li>Color: Blue, Apricot, Pink, ...</li><li>Size: S, M, L, XL, ...</li></ul>
```

- `Name:` 行取 `title`
- `options` 形如 `[{"Color": {"Blue": 图片URL, ...}}, {"Size": ["S", "M", ...]}]`：字典取键按原顺序作为值（如颜色），列表直接作为值（如尺码）
- 属性值规整为 `, ` 分隔；空属性名或空值跳过；名称/值做 HTML 转义
- **不去重**：每次点击都会在最前面再插一份
- 输出块为规整后的紧凑单行

### 4. 保存与导出

- **保存修改**（`Ctrl+S`）：把当前源码区内容规整为紧凑单行写回内存记录的 `body_html`，标记「已修改」，不直接写盘
- **导出 JSON**：另存为 `<原文件名>_edited_YYYYMMDD_HHMMSS.json`；导出前对所有非空 `body_html` 统一 `normalize_html`
- 导出格式：UTF-8（无 BOM）、`ensure_ascii=False`、`indent=2`，保持记录顺序与字段顺序，仅改动 `body_html`，原文件不被修改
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
| `batch_delete.py` | 段落拆分、纯文本归一、整句/关键词匹配与删除 |
| `batch_insert.py` | 新增内容规范化、已含判断、末尾追加 |
| `product_attributes.py` | JSON `options` 属性提取、属性列表块生成、前插 |
| `workbench_ui.py` | 深色主题色板与控件样式 |

`batch_delete.py`、`batch_insert.py`、`product_attributes.py`、`html_format.py` 均为不依赖 tkinter 的纯函数模块，便于单独调用或测试。

## 数据约定

- 写回 JSON 的 `body_html` 统一为**紧凑单行 HTML**（无换行/Tab 缩进）；`normalize_html` 对已经规范的单行 HTML 幂等（原样返回）。
- 除 `body_html` 外不修改记录的任何字段；记录列表顺序保持不变。
- 打开的 JSON 顶层必须是对象数组；若顶层是对象、数组为空或不是合法 JSON，会给出错误提示而不加载。
- 导出前若当前行仍在编辑，会先自动保存到内存再导出。

## 打包为 exe

本工具只依赖 Python 标准库与 tkinter，没有外部资源文件，可直接用 PyInstaller 打成单文件 exe（目标机器无需安装 Python）。

```powershell
# 1) 在虚拟环境安装打包工具（只需一次）
.venv\Scripts\python.exe -m pip install pyinstaller

# 2) 进入本目录打包（从仓库根目录执行）
cd "Utils/Description Design"
..\..\.venv\Scripts\python.exe -m PyInstaller --noconfirm --clean --onefile --windowed `
  --name "DescriptionEditor" --distpath dist --workpath build --specpath build description_gui.py
```

- `--onefile`：产出一个独立 exe；`--windowed`：不弹出黑色控制台窗口
- 构建产物在 `dist/DescriptionEditor.exe`（可重命名为中文名）；`build/` 是临时目录，可删除
- 重新打包前先关闭正在运行的 exe，否则写入会失败
- 若打包后启动异常，可先去掉 `--windowed` 再打一次，在控制台查看报错信息
