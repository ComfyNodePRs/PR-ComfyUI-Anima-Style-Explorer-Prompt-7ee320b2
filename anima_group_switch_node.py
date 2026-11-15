import logging

logger = logging.getLogger(__name__)

MAX_STYLE_SLOTS = 30


def parse_active_style_index(active_style, max_slots: int = MAX_STYLE_SLOTS) -> int:
    """从 '2: cool color palette' 格式的下拉框值中安全提取通道编号 (1..max_slots)。"""
    try:
        raw_prefix = str(active_style).split(":", 1)[0].strip()
        idx = int(raw_prefix)
        if 1 <= idx <= max_slots:
            return idx
        logger.warning(
            "[AnimaDynamicGroupSwitch] active_style 索引超出范围 (%s)，已回退至通道 1",
            active_style,
        )
    except Exception:
        logger.warning(
            "[AnimaDynamicGroupSwitch] 无法解析 active_style (%r)，已回退至通道 1",
            active_style,
        )
    return 1


class AnimaDynamicGroupSwitchNode:
    def __init__(self):
        pass

    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                # 原生 COMBO 列表类型，前端动态同步分组名称并控制对应分组 Bypass 状态
                "active_style": (
                    ["1: Unconnected"],
                    {
                        "tooltip": "选择当前激活的风格通道；未选中的关联画布分组将自动切换为 Bypass 状态。"
                    },
                ),
            },
            "optional": {
                # 支持 1-30 个风格文本通道
                f"text_{i}": (
                    "STRING",
                    {
                        "forceInput": True,
                        "tooltip": f"风格文本输入通道 {i}，可连接对应画布分组内的提示词输出。",
                    },
                )
                for i in range(1, MAX_STYLE_SLOTS + 1)
            },
        }

    RETURN_TYPES = ("STRING",)
    RETURN_NAMES = ("text",)
    FUNCTION = "execute_switch"
    CATEGORY = "Anima2B"

    @classmethod
    def VALIDATE_INPUTS(cls, **kwargs):
        # 放行前端动态生成的选项文本（如 "2: Group Name"）
        return True

    def execute_switch(self, active_style, **kwargs):
        idx = parse_active_style_index(active_style, MAX_STYLE_SLOTS)
        target_key = f"text_{idx}"
        selected_text = kwargs.get(target_key, "")
        return (str(selected_text if selected_text is not None else ""),)
