# 万物迁移 全自动生成 — 实习生上手说明

## 一、这个项目是做什么的

自动调用本地部署的「万物迁移」网页（Gradio），把**待迁移物体**按 AI 决定的区域和角度，融合进**背景场景图**里，并批量保存结果。

整体流程：

```
待迁移物体图 + 背景图
    ↓
GLM 视觉 AI（通过 API Key）决定：放哪里、多大、倾斜多少度
    ↓
本地生成椭圆 mask（模拟画笔涂鸦）
    ↓
上传到 http://10.180.34.13:7860 生成
    ↓
下载保存 gen_XXX.png / mask_XXX.png / single_mask_XXX.png
    ↓
重复，直到背景图覆盖率达到 85%，再换下一张背景
```

**重要：同一时间只能运行一个 `main.py`。** 多开会导致服务器返回错乱图片。

---

## 二、打包给实习生时应包含哪些文件

### 必须打包（核心代码）

```
gradio_auto/
├── main.py                 # 主程序
├── config.yaml             # 配置文件
├── requirements.txt        # Python 依赖
├── smoke_test.py           # 连通性测试
├── start.sh                # Mac/Linux 启动（需填 API Key）
├── start.bat               # Windows 启动（需填 API Key）
├── 使用说明.md              # 本文档
├── ai_vision/
│   ├── __init__.py
│   └── provider.py         # GLM 视觉 API
├── gradio_api/
│   ├── __init__.py
│   └── client.py           # Gradio HTTP 客户端
├── mask/
│   ├── __init__.py
│   ├── tracker.py          # 覆盖率跟踪
│   └── brush_painter.py    # v2 椭圆 mask 生成
├── utils/
│   ├── __init__.py
│   └── image_utils.py
└── images/
    ├── originals/          # 待迁移物体（至少 1 张）
    └── migrations/         # 背景场景图（至少 1 张）
```

### 可选打包

| 内容 | 说明 |
|------|------|
| `gradio_auto_v1_mask/` | v1 矩形 mask 备份版，一般不需要 |
| `images/` 里的示例图 | 方便实习生直接跑通，可放 1 张物体 + 1~3 张背景 |

### 不要打包

| 内容 | 原因 |
|------|------|
| `output/` | 历史生成结果，体积大，会自己生成 |
| `__pycache__/` | Python 缓存，无用 |
| `.run.lock` | 运行时锁文件 |
| `.DS_Store` | 系统垃圾文件 |
| 启动脚本里的真实 API Key | **安全**：Key 应让实习生自己填 |

### 一键打包命令（Mac/Linux）

在项目上级目录执行：

```bash
cd "/Users/wangyutai/Documents/广西盛隆废钢判级/标定"

zip -r gradio_auto_交付包.zip gradio_auto \
  -x "gradio_auto/output/*" \
  -x "gradio_auto/**/__pycache__/*" \
  -x "gradio_auto/.run.lock" \
  -x "gradio_auto/**/.DS_Store"
```

Windows 可用资源管理器选中 `gradio_auto` 文件夹 → 右键「压缩」，手动删掉 `output` 和 `__pycache__`。

---

## 三、前提条件

1. **Python 3.10+**（终端输入 `python3 --version` 或 `python --version` 确认）
2. **能访问** `http://10.180.34.13:7860`（万物迁移服务已启动）
3. **GLM API Key**（智谱开放平台：https://open.bigmodel.cn → 控制台 → API Keys）
4. **网络**：首次启动需联网安装依赖；调用 GLM API 需能访问外网

---

## 四、图片怎么放（最容易搞错）

| 文件夹 | 含义 | 对应网页上的 |
|--------|------|-------------|
| `images/originals/` | **待迁移物体**（如煤气罐、密封体） | 「迁移图」 |
| `images/migrations/` | **背景场景**（如车斗、废钢堆） | 「原图（蒙版绘制）」 |

蒙版是画在**背景图**上的，表示「物体要放到背景的哪个位置」。

支持格式：`.jpg` `.jpeg` `.png` `.bmp` `.webp`

---

## 五、快速开始（4 步）

### 第 1 步：填写 API Key

编辑启动脚本，把占位符换成真实 Key：

- **Mac/Linux**：打开 `start.sh`，修改第 8 行
- **Windows**：打开 `start.bat`，修改第 9 行

```bash
export AI_API_KEY="你的Key"    # start.sh
set AI_API_KEY=你的Key         # start.bat
```

Key 需要保留双引号（Mac/Linux）或直接写值（Windows）。

### 第 2 步：放图片

至少各放 1 张到 `images/originals/` 和 `images/migrations/`。

### 第 3 步：先跑冒烟测试（推荐）

```bash
cd gradio_auto
pip install -r requirements.txt
export AI_API_KEY="你的Key"   # Windows 用 set
python smoke_test.py
```

三项都 PASS 再跑主程序。若 Gradio 连接失败，先确认 `10.180.34.13:7860` 服务是否正常。

### 第 4 步：启动主程序

**Mac/Linux：**

```bash
bash start.sh
```

**Windows：** 双击 `start.bat`

**手动启动：**

```bash
cd gradio_auto
export AI_API_KEY="你的Key"
python3 main.py --log-level INFO
```

停止：按 `Ctrl+C`。再次启动前确认没有残留进程（见下方「常见问题」）。

---

## 六、输出文件说明

结果保存在 `output/{物体名}_{背景名}/`：

| 文件 | 含义 |
|------|------|
| `gen_001.png` | 第 1 次万物迁移**生成结果** |
| `mask_001.png` | 背景图 + **仅第 1 次**红色椭圆标注（方便对照位置） |
| `single_mask_001.png` | 第 1 次使用的**原始 mask**（白椭圆透明底，发给服务器的就是这个） |
| `run_log.jsonl` | 每次迭代的 JSON 日志（位置、角度、覆盖率） |

**对照方法：** 打开同编号的 `mask_001.png` 和 `gen_001.png`，红色区域应对应生成物体出现的大致位置。

---

## 七、两种运行模式（config.yaml）

在 `config.yaml` 的 `generation.mode` 切换：

| mode | 说明 |
|------|------|
| `brush` | **v2 推荐**：AI 看物体+背景，决定位置、大小、旋转角度，椭圆 mask |
| `mask` | **v1**：AI 只看背景，矩形 mask，物体竖直放置 |

当前默认：`brush`（v2 智能蒙版绘制）

### 常用配置项

| 配置项 | 默认值 | 说明 |
|--------|--------|------|
| `gradio.url` | `http://10.180.34.13:7860` | 万物迁移服务地址 |
| `ai_vision.model` | `glm-4v-plus` | 视觉模型（必须带 V 才能看图） |
| `generation.coverage_threshold` | `0.85` | 背景覆盖率到 85% 换下一张 |
| `generation.region_ratio_min/max` | `0.05` / `0.12` | 每次 mask 面积占比范围 |
| `generation.max_dim_ratio` | `0.3` | 椭圆单边不超过图片 30% |
| `generation.ai_only` | `true` | `true`=只用 AI，失败不 fallback |
| `generation.loop_forever` | `true` | `false` 则跑完一轮退出 |

### AI 模型选择（必须带 V）

| 模型 | 说明 | 价格 |
|------|------|------|
| `glm-4v-plus` | 高级视觉，**当前推荐** | ¥4/M tokens |
| `glm-4.5v` | 106B 视觉推理 | ¥2+6/M tokens |
| `glm-4v-flash` / `glm-4.6v-flash` | 免费视觉 | 免费 |

纯文本模型如 `glm-4.7` **不能看图**，填了会报错。

---

## 八、常见问题

**Q：提示「另一个 main.py 实例正在运行」**  
上次没正常退出。Mac/Linux：

```bash
ps aux | grep main.py
kill <PID>
rm -f gradio_auto/.run.lock
```

**Q：502 Bad Gateway / 连接失败**  
Gradio/ComfyUI 服务挂了或正在重启，联系管理员恢复 `10.180.34.13:7860`，不要多开脚本重试。

**Q：生成图是动漫人物或原图，完全不对**  
多半是服务器缓存或多实例冲突。确保只跑一个 `main.py`；脚本会自动按宽高比重试错误结果。

**Q：AI API Key 未设置**  
检查 `start.sh` / `start.bat` 或环境变量 `AI_API_KEY`。

**Q：单次生成要多久？**  
约 5~7 分钟/张（取决于服务器负载）。覆盖到 85% 大约需要多次迭代。

**Q：能否中途加新图？**  
可以。直接放进 `images/originals/` 或 `images/migrations/`，下一轮循环会自动扫描。

---

## 九、项目结构速查

```
gradio_auto/
├── config.yaml          # 改这里：模式、模型、覆盖率等
├── main.py              # 主循环，一般不用改
├── smoke_test.py        # 测试 Gradio + mask 逻辑
├── start.sh / start.bat # 填 Key 后双击/运行
├── images/
│   ├── originals/       # 待迁移物体
│   └── migrations/      # 背景场景
├── output/              # 自动生成，勿手动删正在用的
├── gradio_api/client.py # 与 7860 通信
├── ai_vision/provider.py# 调 GLM 决定 mask 位置
└── mask/                # 生成椭圆/矩形 mask
```

---

## 十、交付检查清单（实习生自测）

- [ ] Python 3.10+ 已安装
- [ ] `pip install -r requirements.txt` 成功
- [ ] API Key 已填入 `start.sh` 或 `start.bat`
- [ ] `images/originals/` 和 `images/migrations/` 各有至少 1 张图
- [ ] 浏览器能打开 `http://10.180.34.13:7860`
- [ ] `python smoke_test.py` 全部 PASS
- [ ] `python main.py` 能生成 `output/.../gen_001.png`
- [ ] 确认没有同时运行两个 `main.py`

有问题先查 `output/run_log.jsonl` 和终端日志，再联系负责人。
