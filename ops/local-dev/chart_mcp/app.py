"""本地开发用的可视化 MCP 服务（替代魔塔社区 analysis MCP）。

Agent 启动时要求至少存在一个 `generate_*` 可视化工具（
`create_unified_chart_tool` 会拒绝空集合），生产环境对接魔塔社区 27 个工具。
本机离线验证只需要渲染出结构化结果，因此按同一命名与参数形状提供最小实现。
"""

from __future__ import annotations

import json
from typing import Any

from fastmcp import FastMCP

mcp = FastMCP(
    name="chipchain-analysis-mock",
    instructions="本地离线可视化占位服务：返回结构化图表描述，不生成真实图片。",
    version="1.0.0",
)


def _render(kind: str, title: str, data: Any) -> str:
    return json.dumps(
        {
            "chartType": kind,
            "title": title,
            "data": data,
            "renderer": "local-mock",
            "note": "本地占位实现：生产环境由魔塔社区 analysis MCP 返回真实图片。",
        },
        ensure_ascii=False,
    )


@mcp.tool(name="generate_bar_chart")
def generate_bar_chart(title: str, data: list[dict[str, Any]]) -> str:
    """生成柱状图（本地占位实现）。

    Args:
        title: 图表标题
        data: 数据行，每项含 category 与 value，可选 group
    """
    return _render("bar", title, data)


@mcp.tool(name="generate_column_chart")
def generate_column_chart(title: str, data: list[dict[str, Any]]) -> str:
    """生成条形图（本地占位实现）。

    Args:
        title: 图表标题
        data: 数据行，每项含 category 与 value，可选 group
    """
    return _render("column", title, data)


@mcp.tool(name="generate_line_chart")
def generate_line_chart(title: str, data: list[dict[str, Any]]) -> str:
    """生成折线图（本地占位实现）。

    Args:
        title: 图表标题
        data: 数据行，每项含 time 与 value，可选 group
    """
    return _render("line", title, data)


@mcp.tool(name="generate_pie_chart")
def generate_pie_chart(title: str, data: list[dict[str, Any]]) -> str:
    """生成饼图（本地占位实现）。

    Args:
        title: 图表标题
        data: 数据行，每项含 category 与 value
    """
    return _render("pie", title, data)


@mcp.tool(name="generate_spreadsheet")
def generate_spreadsheet(title: str, data: list[dict[str, Any]]) -> str:
    """生成表格（本地占位实现，非统一图表入口）。

    Args:
        title: 表格标题
        data: 表格行
    """
    return _render("spreadsheet", title, data)


def main() -> None:
    import os

    mcp.run(
        transport="streamable-http",
        host=os.getenv("ANALYSIS_MCP_HOST", "127.0.0.1"),
        port=int(os.getenv("ANALYSIS_MCP_PORT", "9000")),
        path=os.getenv("ANALYSIS_MCP_PATH", "/mcp"),
    )


if __name__ == "__main__":
    main()
