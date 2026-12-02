"""Pi Rust 工作台的内部分层实现。

依赖方向（单向）：
    kernel ← config / data ← agent ← transcript / ui ← state ← handlers / settings ← app.py

- kernel     路径、配置文件读写、子进程监护、按行 JSON 通道
- config     平台与运行器、模型服务商、项目、偏好、密钥
- data       会话索引与原生存档、附件、用量统计
- agent      pi-rust 会话客户端与进程池
- transcript 聊天条目模型与 HTML 渲染
- ui         页面、侧栏、设置面板、输入区、系统对话框
- state      一次浏览器会话的全部响应式状态与回合操作
- handlers   会话与聊天事件登记
- settings   设置、服务商与项目事件登记
"""
