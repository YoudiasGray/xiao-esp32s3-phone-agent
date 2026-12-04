# Track 2（“眼”）PC 端抓帧环境配置指南

`vision/screen_capture.py` 为 **iOS（AirPlay 投屏窗口）** 与 **Android（ADB / scrcpy）** 提供统一的 PC 端无损抓帧与黑边自动裁剪能力，输出的图像直接供视觉模型识别并返回归一化坐标 `(x%, y%)`。

---

## 1. iPhone AirPlay 投屏抓帧配置

### 方案 A：开源零延迟方案 `FDH2/UxPlay`（推荐，MSYS2 UCRT64）

1. 安装 [MSYS2](https://www.msys2.org/) 并打开 **MSYS2 UCRT64** 终端，安装编译依赖与 GStreamer 运行时：
   ```bash
   pacman -Syu
   pacman -S --needed git cmake make mingw-w64-ucrt-x86_64-gcc \
     mingw-w64-ucrt-x86_64-pkgconf mingw-w64-ucrt-x86_64-openssl \
     mingw-w64-ucrt-x86_64-libplist mingw-w64-ucrt-x86_64-gstreamer \
     mingw-w64-ucrt-x86_64-gst-plugins-base \
     mingw-w64-ucrt-x86_64-gst-plugins-good \
     mingw-w64-ucrt-x86_64-gst-plugins-bad \
     mingw-w64-ucrt-x86_64-gst-libav
   ```
2. 克隆并编译安装 `FDH2/UxPlay`（`uxplay.exe` 默认安装到 `C:\msys64\ucrt64\bin\uxplay.exe`，`find_uxplay()` 会自动探测该路径）：
   ```bash
   git clone https://github.com/FDH2/UxPlay.git
   cd UxPlay && mkdir build && cd build
   cmake .. -G "Unix Makefiles" -DCMAKE_INSTALL_PREFIX=/ucrt64
   make -j$(nproc) && make install
   ```
3. **推荐前后台可切换无弹窗抓帧（默认纯后台，按需浏览器看前台）**：
   使用自带守护脚本静默启动 `UxPlay + GStreamer + 本地实时监控台`，平时**完全不弹出任何桌面窗口**：
   ```powershell
   python -m vision.headless_airplay --name XIAO-Phone-Agent --monitor-port 8765
   # 平时后台自动读取最新一帧（自动裁黑边）
   python -m vision.screen_capture live
   ```
   - iPhone 下拉控制中心 → **屏幕镜像** → 选择 `XIAO-Phone-Agent` 即可。
   - **需要排查或观摩时**：在浏览器打开 `http://127.0.0.1:8765/`，即可看到手机实时画面、AI 最新点击/滑动红框标注，以及每次请求的“分析决策 → 执行步骤 → 实际结果”审计明细；关闭网页标签立即退回零占用纯后台。

4. （可选）带桌面预览窗口模式：
   ```powershell
   # 指定 Direct3D11 视频输出，开启低延迟镜像
   uxplay -vs d3d11videosink -n XIAO-AirPlay
   python -m vision.screen_capture window --title UxPlay
   ```

### 方案 B：免编译 Windows AirPlay 接收端

如果不方便配置 MSYS2，可直接安装任意 Windows 端 AirPlay 投屏软件（如 **AirServer**、**LonelyScreen**、**LetsView / 傲软投屏**），并指定窗口标题关键字抓帧：

```powershell
# 查看当前识别到的镜像窗口（加 --all 可列出全部桌面窗口）
python -m vision.screen_capture targets --all

# 按窗口标题关键字或 HWND 抓帧
python -m vision.screen_capture window --title LonelyScreen
python -m vision.screen_capture window --title AirServer --out .cache/ios.png
```

---

## 2. Android 抓帧配置（ADB + 可选 scrcpy）

1. **ADB（必需）**：安装 Android SDK Platform-Tools，并确保以下任一条件满足以便 `find_adb()` 自动发现：
   - `adb` 已加入系统 `PATH`；
   - 设置环境变量 `ANDROID_HOME` 或 `ANDROID_SDK_ROOT`；
   - 安装在默认目录 `%LOCALAPPDATA%\Android\Sdk\platform-tools\adb.exe`。
2. 手机开启 **开发者选项 -> USB 调试**（或无线调试 `adb pair` / `adb connect`），检查设备在线：
   ```powershell
   python -m vision.screen_capture targets
   ```
3. 直接抓取原生无边框 PNG 截图：
   ```powershell
   python -m vision.screen_capture android
   # 多台设备时指定序列号
   python -m vision.screen_capture android --serial <DEVICE_SERIAL> --max-dim 1280
   ```
4. **scrcpy（可选，仅用于实时人工观察或窗口抓帧）**：
   ```powershell
   winget install Genymobile.scrcpy
   ```
   若同时开启了 `scrcpy` 投屏窗口，也可用 `python -m vision.screen_capture window --title scrcpy` 直接从窗口抓帧。

---

## 3. 为什么黑边自动裁剪对 Track 1 绝对坐标 HID 至关重要

AirPlay 镜像窗口在横竖屏切换或窗口缩放时，会在有效手机画面两侧填充 **Letterbox / Pillarbox 纯黑边**。如果不加裁剪直接送入视觉模型：

- 模型估算的归一化点击坐标 `(x_norm, y_norm) ∈ [0.0, 1.0]` 会包含黑边偏移（例如原本位于画面最左边缘的按钮 `x=0.05`，加上 35% 的左侧黑边后会变成 `x=0.38`）；
- **Track 1（BLE Absolute HID）** 的绝对坐标指针（`tap(x%, y%)`、`swipe(x1%, y1%, x2%, y2%)`）严格映射到 **手机真实显示区域** 的 `[0.0, 1.0]` 范围。

因此，`capture_window(..., auto_crop=True)` 默认通过每行/每列的 95 分位灰度亮度（`crop_black_borders()`）剔除纯黑边框，仅保留真实手机屏幕内容，并记录原始 `raw_width`/`raw_height` 与 `crop_box: [x, y, w, h]`，从而保证视觉识别输出的 `(0.0..1.0)` 归一化坐标可直接与 Track 1 绝对坐标 HID 对齐。
