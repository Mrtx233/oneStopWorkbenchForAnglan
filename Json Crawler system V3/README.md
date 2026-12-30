# Shopify 商品采集与 WooCommerce 导出工具 · V3

从 Shopify 分类链接出发，完成商品采集、内容清洗、属性组合与价格处理，生成可用于 WooCommerce 导入的 CSV 文件。

四个独立的 Python 脚本，采用控制台交互和参数字典配置。各阶段通过 CSV、JSON 文件衔接，方便分步执行、复查数据和继续处理已有结果。

```text
分类链接 → 商品链接 CSV → 商品汇总 JSON → 款式 CSV → WooCommerce CSV
```

## 功能概览

- **链接采集**：分类分页、可选 XPath 提取、历史链接去重与 MD5 补齐。
- **商品采集**：读取 Shopify 商品 JSON，整理标题、分类、描述、价格、图片与选项。
- **内容清洗**：支持描述图片与表格保留、描述转列表、相册跳图和尺码标准化。
- **属性组合**：选择颜色、尺码等维度，按颜色数量上限拆分商品。
- **价格处理**：合并款式表、修正划线价，并按内置价格库进行尺码梯度定价。
- **平台导出**：根据最终属性生成简单商品或多变体商品，输出对应 SKU 和 WooCommerce CSV。
- **分步续跑**：完整商品可跳过重复采集，支持强制刷新；处理失败时提供日志或失败清单。

## 环境准备

- 建议使用 **Python 3.10 或更高版本**。
- 采集阶段需要本机安装 **Chrome 或 Microsoft Edge**。
- 以下示例使用 Windows PowerShell，在仓库根目录执行。

安装所需依赖：

```powershell
python -m pip install DrissionPage pandas certifi
```

> 采集阶段默认使用代理 `http://127.0.0.1:7897`。如果不使用代理，请在参数字典中填写 `{"proxy": ""}`。浏览器未被自动识别时，可通过 `browser_path` 指定其可执行文件。

## 快速开始

建议为每个采集项目建立独立的数据目录，例如 `D:\ShopData\DemoStore`。四个阶段输入**同一个项目路径**，即可衔接处理结果。

| 阶段 | 启动命令 | 主要输出 |
|---|---|---|
| ① 链接采集 | `python "Json Crawler system V3/collect_links.py"` | `Json/<域名>.csv` |
| ② 商品采集 | `python "Json Crawler system V3/collect_products.py"` | `Json/Data Analysis/<域名>.json` |
| ③ 款式整理 | `python "Json Crawler system V3/export_data.py"` | `CSV/<域名>_style.csv` 及配套 JSON |
| ④ 价格与导出 | `python "Json Crawler system V3/export_prices.py"` | 合并表、价格处理表及 `wp-*.csv` |

各脚本启动后均先询问项目路径，再询问参数字典。第一阶段还会询问分类链接字典。

### 通用输入规则

- **项目路径**：直接回车使用脚本所在目录；也可输入已有项目的 `Json` 目录。
- **参数字典**：直接回车使用默认值；只需填写想修改的参数。
- **多行字典**：粘贴完成后，再输入一个空行结束。
- 支持 JSON 或 Python 字典。布尔值使用 `true/false` 或 `True/False`，**不要加引号**。
- JSON 中的 Windows 路径需要转义反斜杠，例如 `"C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe"`。

已有相应输入文件时，可以直接运行后续阶段，无需每次从第一阶段开始。

## ① 采集商品链接

```powershell
python "Json Crawler system V3/collect_links.py"
```

依次输入：**项目路径 → 采集参数字典 → 分类链接字典**。

采集参数默认值：

```json
{
  "max_pages": 0,
  "xpath": "",
  "proxy": "http://127.0.0.1:7897",
  "browser_path": "",
  "fill_md5_only": false
}
```

| 参数 | 说明 |
|---|---|
| `max_pages` | 每个分类最多采集页数；`0` 表示不限，不能为负数 |
| `xpath` | 可选的商品链接提取表达式；留空使用默认提取方式 |
| `proxy` | 浏览器代理；空字符串表示关闭 |
| `browser_path` | Chrome 或 Edge 可执行文件路径；留空自动查找 |
| `fill_md5_only` | 设为 `true` 时只补齐历史 CSV 的空 MD5，不采集网页 |

分类链接支持一个分类对应一个或多个网址：

```json
{
  "Tops": "https://example.com/collections/tops",
  "Dresses": [
    "https://example.com/collections/dresses",
    "https://example.com/collections/new-dresses"
  ]
}
```

结果按域名保存，列结构为：

```csv
title,url,md5
Tops,https://example.com/products/example-top,自动生成的MD5
```

支持手工添加商品链接：将分类和网址写入对应域名 CSV，MD5 可留空。再次运行第一阶段时，会自动检查并补齐缺失值，已有非空值保持不变。

**只补齐 MD5** 时，在参数字典中输入：

```json
{"fill_md5_only": true}
```

此时跳过分类链接输入，不启动浏览器。分类索引、恢复副本不会作为商品链接表处理。

第一阶段也兼容 `--max-pages`、`--xpath`、`--proxy`、`--browser-path`、`--fill-md5-only` 命令行参数。命令行设置作为本次字典的默认值，字典中显式填写的值优先。

## ② 采集与清洗商品

```powershell
python "Json Crawler system V3/collect_products.py"
```

读取项目 `Json/` 下的域名链接 CSV，采集并保存商品汇总。

参数默认值：

```json
{
  "skip_image_positions": [],
  "use_standard_sizes": false,
  "keep_description_images": false,
  "keep_description_tables": false,
  "description_to_ul": false,
  "refresh_existing": false,
  "browser_path": "",
  "proxy": "http://127.0.0.1:7897"
}
```

| 参数 | 说明 |
|---|---|
| `skip_image_positions` | 跳过指定相册位置，例如 `[1, -1]` 跳过首图和末图；不接受 `0` |
| `use_standard_sizes` | 按尺码数量替换为预设字母尺码序列；不是按商品实际尺寸推算 |
| `keep_description_images` | 保留商品描述中的图片 |
| `keep_description_tables` | 保留商品描述中的表格 |
| `description_to_ul` | 将描述可见文本整理为无序列表，会丢弃原有图文结构 |
| `refresh_existing` | 强制重新采集已有商品，用于更新价格、描述等信息 |
| `browser_path` / `proxy` | 浏览器路径及代理设置 |

商品汇总包含以下核心字段：

```text
url, title, fennei, body_html, price, compare_at_price,
images, option_counts, options
```

其中 `title` 为商品名称，`fennei` 为分类名称；记录还可包含币种、MD5 和清洗模式等信息。

默认跳过完整的历史记录。需要同步源站最新内容时，请使用 `{"refresh_existing": true}`。相册跳图策略变化、部分选项明细缺失等情况也会触发相应补采。

### 币种处理

程序尝试识别店铺币种，将非 USD 价格换算为 USD，并在项目目录缓存当日汇率。汇率不可用时保留原金额与原币种；当天请求失败后不反复请求汇率接口。

**请在继续导出前确认币种状态，不要将“已经保存商品”视为“已经成功换汇”。**

## ③ 整理属性与导出款式表

```powershell
python "Json Crawler system V3/export_data.py"
```

读取商品汇总 JSON，按所选属性组合生成款式表，并输出逐行对应的商品 JSON。

参数默认值：

```json
{
  "options": ["Color", "Size"],
  "include_other_options": false,
  "color_images_only": false,
  "gallery_image_limit": 4,
  "option_limits": {},
  "allow_unconverted_currency": false
}
```

| 参数 | 说明 |
|---|---|
| `options` | 参与组合的属性，默认选择颜色和尺码；`[]` 表示不选择属性 |
| `include_other_options` | 将商品实际出现的其他属性也纳入组合 |
| `color_images_only` | 输出颜色属性时只使用颜色图，不补相册图 |
| `gallery_image_limit` | 未输出颜色属性时的相册补图上限；`0` 表示不补 |
| `option_limits` | 每行颜色数量上限，例如 `{"Color": 3}`；超出时拆成多行 |
| `allow_unconverted_currency` | 明确允许未换汇或未知币种的数值进入导出；默认禁止 |

使用提示：

- 最多输出 **三个属性维度**。多值 `Type` 以 `Style` 输出。
- 按颜色拆成多行时，每行使用对应的颜色图，并生成独立商品标识。
- 未拆色且输出颜色属性时，最多补充 4 张相册图；未输出颜色时使用 `gallery_image_limit`。
- 款式字符串超过长度上限的商品会被跳过，并记录到失败清单。

款式 CSV 固定包含 11 列：

```text
title,name,price1,price2,styles1,styles2,styles3,src_links,link-href,details,md5
```

> 默认只接受已确认的 USD 记录。`allow_unconverted_currency` **不会执行换汇**；款式表和 WooCommerce CSV 均不携带币种列。只有已自行核对金额及目标店铺币种时，才应开启此选项。

## ④ 价格处理与 WooCommerce 导出

```powershell
python "Json Crawler system V3/export_prices.py"
```

读取项目 `CSV/` 下的款式表，执行合并、所选价格处理及 WooCommerce 导出。也可输入独立款式表所在的目录。

参数默认值：

```json
{
  "make_raw_prices": false,
  "match_prices": true,
  "price_spread_percent": 30,
  "window_lower": 0.75,
  "window_upper": 1.25
}
```

| 参数 | 说明 |
|---|---|
| `make_raw_prices` | 生成原价修正表，将低于售价的划线价调整为售价 |
| `match_prices` | 启用内置价格库匹配和尺码梯度定价 |
| `price_spread_percent` | 同款最高价相对最低价的涨幅上限，范围为 `0`～`100` |
| `window_lower` / `window_upper` | 候选价格窗口系数，满足 `0 < 下界 ≤ 上界` |

**默认开启价格匹配，会改变采集价格。** 如果只想合并并导出采集价格，使用：

```json
{
  "make_raw_prices": false,
  "match_prices": false
}
```

| 原价修正 | 价格匹配 | 导出位置 |
|---|---|---|
| 关闭 | 关闭 | `合并/` |
| 开启 | 关闭 | `原价/` |
| 关闭 | 开启 | `价格匹配/` |
| 开启 | 开启 | 分别输出原价版与价格匹配版 |

用于 WooCommerce 导入的是对应目录内 **`wp-` 开头的 CSV**，不是中间款式表或合并表。

## 项目数据目录

以下为常见产物；未启用的价格流程不会生成相应输出文件。

```text
项目目录/
├── exchange_rates.json                 # 当日汇率缓存（需要换汇时生成）
├── Json/
│   ├── example.com.csv                  # 商品链接与 MD5
│   ├── links_index.csv                  # 分类链接记录
│   ├── _stage01_failures.txt            # 链接阶段失败清单（有失败时）
│   └── Data Analysis/
│       ├── example.com.json             # 商品汇总
│       └── _stage02_failures.txt        # 商品阶段失败清单（有失败时）
├── CSV/
│   ├── example.com_style.csv            # 款式表
│   ├── example.com_style.json           # 配套商品记录
│   ├── _stage03_manifest.json           # 本轮导出记录，由程序维护
│   └── _stage03_failures.txt            # 款式阶段失败清单（有失败时）
├── 合并/
├── 原价/
└── 价格匹配/
```

请保留程序维护的导出记录。发现导出尚未完成时，应先完成或重跑第三阶段，不要通过删除记录绕过检查。

## MD5 与 SKU

MD5 与 SKU 分别承担不同职责：

| 标识 | 用途 | 生成方式 |
|---|---|---|
| 来源 MD5 | 标识采集到的来源商品 | 第一阶段对规范化链接计算，不包含分类名 |
| 父商品 SKU | 标识多变体商品的父商品 | 根据最终商品标识生成，格式如 `SKU12345678` |
| 简单商品／变体 SKU | 标识可销售的商品或具体属性组合 | 根据商品标识及属性内容生成，格式如 `1ABCD-2EFGH-3JKLM` |

第一阶段不预先生成最终 SKU，因为属性选择和颜色拆分可能改变导出商品结构。后续导出时再按最终类型生成编号；仅调整变体排列顺序，不改变同一属性组合的 SKU。

导入已有店铺前，请核对线上商品的 SKU。**不同生成规则产生的 SKU 不应直接当作旧商品的更新标识**，否则可能创建重复商品。

## 使用须知

- **适用范围**：面向可访问 Shopify 风格商品 JSON 的站点，不是通用网页或所有电商平台的采集器。
- **授权与访问**：仅处理你有权访问和使用的数据，遵守目标站点条款、访问限制与适用法律。
- **价格与变体**：采集价格使用变体众数，导出属性按所选维度生成组合，不保留完整的原始库存及可售组合约束。
- **尺码与描述**：启用标准尺码会按数量替换取值；描述清洗也可能删除内容。请先用少量商品确认结果符合业务需求。
- **图片处理**：输出图片链接，不负责将图片下载或上传到目标 WordPress 站点。
- **文件占用**：运行前关闭 Excel、WPS 中正在打开的目标 CSV；出现恢复副本时先核对文件和日志，不要直接覆盖业务数据。
- **正式导入**：先备份现有店铺数据并做少量试导入，重点检查币种、价格、SKU、属性、分类和图片。
