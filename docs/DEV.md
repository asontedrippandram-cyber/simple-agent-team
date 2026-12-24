# 开发与本地验收说明

## 自动化测试

```bash
python3 -m unittest discover -s tests -v
python3 -m unittest discover -s acceptance_tests -v
```

测试使用假 agent 与隔离的临时 `DUET_HOME`，不消耗 token，也不会改动本机真实项目注册表。

## 静态检查与格式化

```bash
ruff check .        # 配置见 pyproject.toml
ruff format .
```

## 本地 Web 验收与产物保留策略

本地 Web 验收复用已登记的浏览器配置。历史产物合计上限 10 GB，每个入口和层级保留最近 2 次成功、2 次失败，交付备份保留 1 份已验证版本。共享可重建缓存只保留当前一套，上限 5 GB。清理从项目的 `web-qa` 目录开始，持有实例锁并核对 `registration.json`、占用和保留标记后，按清单轮换旧截图和日志。浏览器配置、活跃数据及唯一恢复点单独计量、保留。
