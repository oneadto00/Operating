"""ComfyUI CourseShorts custom node registry and exports."""

from operating.nodes.assembly_node import CSFFmpegAssemble
from operating.nodes.compliance_node import CSComplianceGate
from operating.nodes.package_node import CSBuildPublishPackage
from operating.nodes.qc_node import CSQualityCheck
from operating.nodes.script_node import CSArkScriptGen
from operating.nodes.subtitle_node import CSSubtitleGenerate
from operating.nodes.topic_node import CSLoadApprovedTopic
from operating.nodes.tts_node import CSDoubaoTTS
from operating.nodes.visual_node import CSArkSeedance, CSArkSeedream, CSVolcVisualProcess

NODE_CLASS_MAPPINGS: dict[str, type] = {
    "CSLoadApprovedTopic": CSLoadApprovedTopic,
    "CSArkScriptGen": CSArkScriptGen,
    "CSComplianceGate": CSComplianceGate,
    "CSDoubaoTTS": CSDoubaoTTS,
    "CSArkSeedream": CSArkSeedream,
    "CSArkSeedance": CSArkSeedance,
    "CSVolcVisualProcess": CSVolcVisualProcess,
    "CSSubtitleGenerate": CSSubtitleGenerate,
    "CSFFmpegAssemble": CSFFmpegAssemble,
    "CSQualityCheck": CSQualityCheck,
    "CSBuildPublishPackage": CSBuildPublishPackage,
}

NODE_DISPLAY_NAME_MAPPINGS: dict[str, str] = {
    "CSLoadApprovedTopic": "CS Load Approved Topic",
    "CSArkScriptGen": "CS Ark Script Gen",
    "CSComplianceGate": "CS Compliance Gate",
    "CSDoubaoTTS": "CS Doubao TTS",
    "CSArkSeedream": "CS Ark Seedream Image",
    "CSArkSeedance": "CS Ark Seedance Video",
    "CSVolcVisualProcess": "CS Volc Visual Process",
    "CSSubtitleGenerate": "CS Subtitle Generate (ASS)",
    "CSFFmpegAssemble": "CS FFmpeg Assemble",
    "CSQualityCheck": "CS Quality Check (4D)",
    "CSBuildPublishPackage": "CS Build Publish Package",
}

__all__ = [
    "CSArkScriptGen",
    "CSArkSeedance",
    "CSArkSeedream",
    "CSBuildPublishPackage",
    "CSComplianceGate",
    "CSDoubaoTTS",
    "CSFFmpegAssemble",
    "CSLoadApprovedTopic",
    "CSQualityCheck",
    "CSSubtitleGenerate",
    "CSVolcVisualProcess",
    "NODE_CLASS_MAPPINGS",
    "NODE_DISPLAY_NAME_MAPPINGS",
]
