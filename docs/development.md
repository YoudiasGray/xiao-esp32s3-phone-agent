# 开发与发布指南（Development & Release）

## 1. 协作分支与 PR 工作流

- **严禁直接向 `main` 分支推送代码**。所有改动都在独立分支开发并通过 Pull Request 合并：
  ```bash
  git checkout -b feat/your-feature main
  # 开发并本地验证后
  git push -u origin feat/your-feature
  gh pr create --base main --head feat/your-feature
  ```

---

## 2. 固件双板编译与版本注入

版本号统一维护在根目录 [VERSION](../VERSION) 中，PlatformIO pre-script [firmware/inject_version.py](../firmware/inject_version.py) 在编译阶段自动注入 `FW_VERSION` 和 `BOARD_VARIANT`。

```bash
# 仅编译标准版 XIAO ESP32S3 (8MB)
pio run -d firmware -e xiao_esp32s3

# 仅编译 XIAO ESP32S3 Plus (16MB)
pio run -d firmware -e xiao_esp32s3_plus

# 同时编译两个板型
pio run -d firmware -e xiao_esp32s3 -e xiao_esp32s3_plus
```

编译完成后可直接拿到两个可直接 `0x0` 整片烧录的产物：
- `firmware/.pio/build/xiao_esp32s3/firmware.factory.bin`
- `firmware/.pio/build/xiao_esp32s3_plus/firmware.factory.bin`

---

## 3. 本地自动化测试

```bash
# 1. MCP Server 与自学习 Playbook 单元测试 + 真实 stdio 端到端测试
python -m unittest mcp_server/test_mcp_server.py -v

# 2. PC 端屏幕采集与黑边自动裁切测试
python -m unittest vision/test_screen_capture.py -v

# 3. 跨端 Skill 格式与镜像一致性检查
python scripts/install_skill.py --check

# 4. 真机硬件自检（连接 XIAO ESP32S3 / Plus 后运行）
python host/test_ble_web.py
```

---

## 4. 自动构建与发版机制（GitHub Actions）

- **CI 检查（`.github/workflows/ci.yml`）**：每次 PR 到 `main` 或推送 `main`，自动在 `ubuntu-latest` 上编译双板型固件（`xiao_esp32s3` + `xiao_esp32s3_plus`）并运行 Python 单元测试与 Skill 校验。
- **自动发版（`.github/workflows/release.yml`）**：以下任一条件会自动触发生成 **GitHub Release** 并上传双板 `*-factory.bin`、`*-ota.bin`、`*-skill-bundle.zip` 与 `SHA256SUMS.txt`：
  1. 在 `main` 上升级根目录 [VERSION](../VERSION) 文件内容（如 `1.0.0` → `1.0.1`）并通过 PR 合入（自动创建对应 `v1.0.1` Tag 并发布 Release）。
  2. 直接推送以 `v` 开头的版本 Tag（如 `git tag v1.0.1 && git push origin v1.0.1`）。
  3. 在 GitHub Actions 页面手动触发 `workflow_dispatch`。

---

## 5. 公共仓库隐私自查清单

提交与推流 PR 前，请确认以下项目不包含任何本机或私人敏感信息：
- 不提交本地学习产出的 `playbooks/local/*.yaml`（已由 `.gitignore` 排除）。
- 不提交 `android-app/local.properties`、个人 Wi-Fi SSID/密码、本地 HTTP 代理 IP 或本机绝对用户名路径。
- 运行如下自检命令（预期应返回空结果 / 无命中）：
  ```bash
  git grep -n -E "192\.168\.1\.28|password.*=.*[^\"\"]"
  ```
