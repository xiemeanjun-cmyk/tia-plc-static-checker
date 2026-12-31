# 博途程序检查（tia-plc-static-checker）

面向西门子博途（TIA Portal）PLC 程序的离线静态检查工具。

默认使用**免 Openness 原生直读引擎**，无需在本机安装或启动博途、无需同版本 Openness 组件或注册表白名单，直接解析 `.zap*` 归档与 `.ap*` 工程（内部 `System/PEData.plf`），以及导出的 SimaticML `.xml` 和 `.scl` 源文件，离线检查双线圈、背景实例复用、边沿位复用、SCL 数据流与 S7-GRAPH 顺控死锁等常见程序问题。

![博途程序检查 v0.5 主界面](docs/screenshot-main.png)

## 主要特性

- **免 Openness 直读**：`src/plf_reader.py` 仅使用 Python 标准库直接解析 `System/PEData.plf`（ObjectFrame 二进制流、内嵌 zlib 与 UTF-8 XML 子流），同时支持 `.zap14`~`.zap21` 归档、`.ap14`~`.ap21` 工程（含工程根目录识别）、SimaticML `.xml` 与 `.scl` 纯文本。
- **28 项通用检查规则**：覆盖跨块资源冲突（`PRJ001`~`PRJ005`）、LAD/FBD 能流与接线（`LAD001`~`LAD006`）、SCL 语法与数据流（`SCL001`~`SCL008`）、S7-GRAPH 顺控拓扑与并行死锁（`GR001`~`GR009`）。
- **仿博途停靠式桌面工作台**：`src/app.py`（PyQt6）提供左侧 `项目树`（按问题级别与 `OB`/`FB`/`FC`/`DB` 程序块分组，带状态角标）、中部高密度表格（支持表头排序、级别按钮与关键字筛选、右键菜单与 `Ctrl+C` 复制）、底部 `巡视窗口`（完整位置、排查说明与检查概况）及可点击分段状态栏；支持文件/目录拖拽导入。
- **零依赖报告导出**：`src/xlsx_export.py` 直接生成原生 OpenXML `.xlsx`（含 `问题明细`、`检查范围`、`汇总统计` 三张工作表，浅灰表头、细网格线、冻结首行与自动筛选）和 UTF-8 BOM `.csv`。
- **CLI 批处理与退出码**：核心引擎与命令行入口 `src/audit.py` 不依赖任何第三方库，可接入脚本或 CI 流程。
- **可选 Openness 回退导出**：在命令行显式传入 `--use-openness` 时，可调用自行编译的 `native/ArchiveExport.cs`（V18/V19/V20）通过本机 Openness 还原 `.zap*` 并导出 XML 再检查。

## 检查规则清单

### 1. 全站跨块与实例冲突（`PRJ`）

| 规则 | 级别 | 说明 |
| :--- | :--- | :--- |
| `PRJ001` | 不合规 | **跨块全局双线圈**：同一 PLC 内多个不同程序块均使用普通线圈写入同一全局 DB 位、全局变量或 `%Q/%M` 地址。 |
| `PRJ002` | 复核 | **普通线圈与置复位混写**：同一变量既被普通线圈每周期无条件刷新，又在其他位置被 `S/R` 锁存写入。 |
| `PRJ003` | 错误 / 不合规 | **背景实例重复调用冲突**：多个调用处共用了同一个定时器（`TON/TOF/TP`）、边沿（`R_TRIG/F_TRIG`）或 `FB` 背景实例（含多重背景与全局背景 DB）。 |
| `PRJ004` | 错误 | **边沿存储位复用冲突**：多处 `PContact / NContact / P_TRIG / N_TRIG` 共用了同一个边沿记忆位，导致后扫边沿失效。 |
| `PRJ005` | 复核 | **孤立未调用程序块**：当整站存在 `OB` 入口时，从所有 `OB` 出发均无任何调用链指向的 `FB/FC`。 |

### 2. LAD / FBD 能流图与块内接线（`LAD`）

支持多层数组常量下标（如 `"D1_IO".AG[0].Y[1]`）、位切片（`.%X0`）、`%I/%Q/%M` 绝对地址与多分支并联网络。

| 规则 | 级别 | 说明 |
| :--- | :--- | :--- |
| `LAD001` | 错误 / 不合规 | **块内双线圈**：同一网络不同并联支路重复普通线圈写同一变量（`错误`），或同块跨网络重复普通线圈写同一变量（`不合规`）。 |
| `LAD002` | 错误 / 不合规 | **串联正反触点矛盾**：同一串联能流路径同时串联同一变量的常开与常闭触点（死支路）。 |
| `LAD003` | 不合规 | **串联重复触点**：同一串联路径重复串联同一变量的多个同极性触点（常见于复制后漏改变量名）。 |
| `LAD004` | 不合规 | **同条件同时置位与复位**：完全相同的能流触发路径同时驱动同一变量的 `S` 与 `R` 线圈。 |
| `LAD005` | 不合规 / 复核 | **调试常通短接或常断屏蔽**：并联支路中用 `AlwaysTRUE` 等常通触点直接旁路了其他真实逻辑触点，或目标支路串联常断条件被永久屏蔽。 |
| `LAD006` | 错误 | **比较器自身比较**：`Eq / Ne / Lt / Gt / Le / Ge` 两侧输入为完全相同的变量或常量。 |

### 3. SCL 语法、数据流与扫描周期隐患（`SCL`）

支持 `.scl` 纯文本、Openness `StructuredText` XML（含 `REGION` 分区与块注释）及工程内嵌 `<SCLSource>`。

| 规则 | 级别 | 说明 |
| :--- | :--- | :--- |
| `SCL001` | 错误 / 复核 | `IF / ELSIF / WHILE / UNTIL` 条件为布尔常量恒真/恒假，或比较运算两侧为同一变量（`#x = #x`）。 |
| `SCL002` | 错误 | `/` 或 `MOD` 除数为零常量（覆盖 `0`、`0.0`、`16#0`、`2#0`、`INT#0`、`REAL#0.0` 等）。 |
| `SCL003` | 错误 | 同一 `CASE` 内单值标签、逗号多值列表（`1, 2:`）或范围区间（`10..20:`）重复或交叉重叠。 |
| `SCL004` | 不合规 | `VAR_TEMP` 临时标量变量在首次赋值前即被读取（可能读到随机残留值）。 |
| `SCL005` | 不合规 | 在 `IF / CASE` 条件分支内调用定时器（`TON/TOF/TP`）或边沿（`R_TRIG/F_TRIG`），分支跳过时状态冻结。 |
| `SCL006` | 复核 | 对 `REAL / LREAL` 浮点数直接使用 `=` 或 `<>` 精确判等。 |
| `SCL007` | 错误 / 不合规 | `FOR` 循环 `BY` 步长为 `0`，或在循环体内直接给循环控制变量重新赋值。 |
| `SCL008` | 错误 | 数组常量下标超出块接口声明的 `Array[lo..hi]` 边界范围。 |

### 4. S7-GRAPH 顺控拓扑与死锁（`GR`）

| 规则 | 级别 | 说明 |
| :--- | :--- | :--- |
| `GR001` | 错误 | 同一顺序器内步、转换或分支编号重复。 |
| `GR002` | 错误 | 连接引用了未声明的节点，或节点标记为缺失。 |
| `GR003` | 不合规 | 顺序器未声明初始步（`Init`）。 |
| `GR004` | 不合规 | 从任一初始步均无静态路径可达的孤立步或转换。 |
| `GR005` | 不合规 | 节点无后继连接且无显式结束符。 |
| `GR006` | 不合规 / 复核 | 转换线圈直连电源轨无等待条件，或被常通/常断信号强制短接/锁死。 |
| `GR007` | 错误 / 不合规 | 转换条件串联路径存在同变量正反触点矛盾或重复串联。 |
| `GR008` | 错误 | 顺控连接违反“步（`Step`）↔ 转换（`Transition`）”严格交替规则。 |
| `GR009` | 错误 | 并行分支（`SimBegin / AND`）存在子支路未经过并行汇合点（`SimEnd`）直接跳出，导致汇合永久死锁。 |

> 另包含 `GR000` 覆盖提示，用于在遇到无法识别的 GRAPH 结构或跨顺序器连接时标记 `未核验`。

## 快速开始

### 方式一：直接下载独立 EXE（Windows 10/11 64 位）

前往本仓库 [Releases](https://github.com/xiemeanjun-cmyk/tia-plc-static-checker/releases) 下载 `v0.5` 附件 `tia-plc-static-checker-v0.5-win64.exe`（原 `博途程序检查.exe`），无需安装 Python、博途或 Openness，双击即可运行。

可将 `.zap*` 归档、`.ap*` 工程、`.xml` / `.scl` 文件或目录直接拖入窗口，或通过工具栏「打开文件 / 打开目录」选择后按 `F5` 开始检查。

常用快捷键：
- `Ctrl+O` / `Ctrl+Shift+O`：打开文件 / 打开目录
- `F5` / `Shift+F5`：开始检查 / 停止检查
- `Ctrl+F`：聚焦关键字筛选框
- `Esc`：重置筛选条件
- `Ctrl+1` / `Ctrl+2`：切换 `问题明细` / `检查范围` 页签
- `Ctrl+S`：导出 `.xlsx` 或 `.csv` 报告
- `Ctrl+C`：复制当前表格行

### 方式二：从源码运行 GUI

要求：Python 3.10+、`PyQt6`。

```powershell
pip install -r requirements.txt
python -X utf8 .\src\app.py
```

Windows 下也可直接双击 `启动.cmd`。仓库内置 `示例/` 目录（含 `01_SCL典型错误.scl`、`02_LAD双线圈与实例冲突.xml`、`03_LAD跨块双线圈.xml`、`04_GRAPH死锁与不可达.xml`），启动后可在菜单 `文件 -> 运行示例检查` 中体验。

### 方式三：命令行批处理（零第三方依赖）

仅运行命令行检查引擎 `src/audit.py` 时，不需要安装 `PyQt6`：

```powershell
python -X utf8 .\src\audit.py ".\示例" --xlsx ".\示例检查报告.xlsx"
python -X utf8 .\src\audit.py "D:\备份\现场整站.zap18" --xlsx "D:\归档审查.xlsx"
python -X utf8 .\src\audit.py "D:\工程\PLC01.ap20" --csv "D:\工程审查.csv"
```

退出码说明：
- `0`：扫描完成，无 `错误`、无 `不合规`、无代码 `未核验` 缺口（数据 DB 与空系统 OB 归为 `跳过`，不影响退出码 `0`；仍可能包含 `复核` 项）。
- `1`：参数错误或报告写入失败。
- `2`：检出 `错误` 或 `不合规` 项。
- `3`：未检出 `错误`/`不合规`，但存在未支持格式等导致的 `未核验`/`部分检查` 项。

### 自行打包 EXE（Windows）

```powershell
pip install -r requirements.txt pyinstaller
pyinstaller --clean --noconfirm .\packaging\tia-plc-static-checker.spec
```

输出文件位于 `dist\博途程序检查.exe`。

## 目录结构

```text
├── src/
│   ├── app.py            # PyQt6 桌面工作台主界面（v0.5）
│   ├── ui_theme.py       # 灰调工程工作台样式与矢量图标
│   ├── audit.py          # 调度入口与 CLI（零第三方依赖）
│   ├── models.py         # 统一 PLC IR、Finding/Coverage/Report 数据结构
│   ├── plf_reader.py     # 免 Openness 直读 .zap* / .ap* / PEData.plf 解析器
│   ├── xml_reader.py     # SimaticML XML 与 .scl 接口/源码解析器
│   ├── lad_rules.py      # LAD/FBD 能流 DAG 分析与规则（LAD001~006）
│   ├── scl_rules.py      # SCL 语法/数据流/越界规则（SCL001~008）
│   ├── graph_rules.py    # S7-GRAPH 拓扑与并行死锁规则（GR001~009）
│   ├── project_rules.py  # 跨块冲突与 OB 可达性规则（PRJ001~005）
│   ├── xlsx_export.py    # 零依赖 OpenXML (.xlsx) 与 CSV 报告导出
│   └── archives.py       # 可选 Openness 导出适配器调用封装
├── native/
│   └── ArchiveExport.cs  # 可选 C# Openness 辅助导出源码（V18/V19/V20）
├── packaging/
│   ├── tia-plc-static-checker.spec
│   └── version_info.txt
├── assets/
│   └── app_icon.png
├── app.ico
├── 示例/                 # 4 份合成测试样例（SCL / LAD / GRAPH）
├── docs/
│   └── screenshot-main.png
├── 启动.cmd
├── requirements.txt
└── LICENSE
```

## 客观边界与使用提示

- **Know-How 保护块**：勾选专有技术密码保护的块正文已加密无法读取，工具会标记为 `跳过`（不计入错误或 `未核验`）。
- **活跃块与未调用块区分**：当整站存在 `OB` 入口且跨块冲突涉及未从 `OB` 调用链触达的块时，`PRJ001 / PRJ003 / PRJ004` 会自动降级为 `复核` 并标出未调用块名。
- **未保存的改动**：直读 `.ap*` 工程只读取磁盘最后一次保存的内容；若博途中有未保存改动，请先在博途中保存后再扫描。
- **安全程序块（F-PLC）**：安全块与部分系统生成的运行时内部块会自动跳过，不在常规逻辑检查范围内。
- **可选 Openness 回退**：本仓库仅提供 `native/ArchiveExport.cs` 源码，不包含已编译的 `ArchiveExport.exe`；若需启用 `--use-openness`，请使用 .NET Framework 对应 `csc.exe` 分别定义 `TIA18` / `TIA19` / `TIA20` 并引用本机 `Siemens.Engineering.dll` 编译至 `native\v18\`、`native\v19\`、`native\v20\`。临时工作目录可通过环境变量 `TIA_AUDIT_WORK_DIR` 指定。

## 版本与修复记录

- **v0.5**：重构为仿博途三栏停靠工作台界面（`项目树` / `工作区` / `巡视窗口` 与分段状态栏）；修复 `src/lad_rules.py` 中 `Not`（取反）指令前置单触点时返回 `list` 而非 `tuple`，导致下游串联节点触发 `TypeError: can only concatenate list (not "tuple") to list` 的问题。

## 开源协议

本项目基于 [MIT License](LICENSE) 开源。
