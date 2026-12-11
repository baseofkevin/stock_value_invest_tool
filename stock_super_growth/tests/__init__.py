"""超级成长的测试：不联网、不起服务、不写真库。

    python3 -m unittest discover -s stock_super_growth/tests -t .

四个文件对应四个纯逻辑层（`pool` / `screen` / `reports` / `store`）+ CLI 的参数解析。
**故意不测"取数"**：那部分在 `stock_data_fetch`（那里有它自己的一整套测试），
这里只钉"拿到数字之后怎么判、往哪写、文件名怎么起"。
"""
