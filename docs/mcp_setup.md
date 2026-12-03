# MCP Server 接入指南（Claude Desktop / Cursor）

「小苏」内置符合官方协议的 `FastMCP` stdio 服务（`xiaosu/mcp/server.py`），暴露以下 6 个工具：
- `search_kb`：检索公司制度、入职指南、FAQ、差旅及资产规范
- `search_employees`：按姓名或部门查找员工编号与入职日期
- `get_employee`：按员工编号查详情
- `get_attendance`：查询员工指定日期范围内的考勤明细与出勤天数
- `get_orders`：查询历史订单明细与净销售额统计
- `ask_xiaosu`：调用完整小苏引擎综合问答

## Claude Desktop / Cursor 配置示例

将以下配置添加到 `claude_desktop_config.json` 或 Cursor MCP 设置中（替换路径为你的本机项目目录）：

```json
{
  "mcpServers": {
    "xiaosu-assistant": {
      "command": "uv",
      "args": [
        "run",
        "--directory",
        "/path/to/xiaosu-employee-assistant",
        "--no-sync",
        "python",
        "-m",
        "xiaosu.mcp.server"
      ]
    }
  }
}
```

## 快速自检

```bash
uv run python -m xiaosu.mcp.server --self-check
```
