# 自愿赞赏交接

中文 README 和两套桌面界面共用 `docs/wechat-appreciation.jpg`。桌面入口随下次发版提供。

- 维护者已确认赞赏码归属。保留完整 JPEG 数据，去除图片结束标记之后的 24 字节，解码像素与原图一致。
- `src/appreciation.py` 复用 OK 的弹窗，校验本地图片后显示。若更换赞赏码，请重新核对收款人，同时更新图片和摘要。
- `src/preview.py` 安装原版入口，`src/look/shell.py` 给新界面保留独立按钮。入口不加入任务或切页队列。
- 使用 Python 3.12 和 ok-script 3.0.26 离屏检查两种侧栏、明暗主题和高缩放；没有发起付款。
- 界面和发布检查见 `tests/test_appreciation.py`、`tests/test_distribution.py`。本次不改版本号。
