from .anima_template_node import Anima2BPromptTemplate1Node, Anima2BPromptTemplate2Node
from .anima_group_switch_node import AnimaDynamicGroupSwitchNode

NODE_CLASS_MAPPINGS = {
    "Anima2BPromptTemplate1": Anima2BPromptTemplate1Node,
    "Anima2BPromptTemplate2": Anima2BPromptTemplate2Node,
    "AnimaDynamicGroupSwitch": AnimaDynamicGroupSwitchNode,
}

NODE_DISPLAY_NAME_MAPPINGS = {
    "Anima2BPromptTemplate1": "Anima 2B Prompt Template 1",
    "Anima2BPromptTemplate2": "Anima 2B Prompt Template 2",
    "AnimaDynamicGroupSwitch": "Anima 2B Dynamic Group Switcher",
}

WEB_DIRECTORY = "./js"

__all__ = ["NODE_CLASS_MAPPINGS", "NODE_DISPLAY_NAME_MAPPINGS", "WEB_DIRECTORY"]
