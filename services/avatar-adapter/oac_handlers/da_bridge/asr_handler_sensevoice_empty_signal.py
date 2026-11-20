import re
from typing import Dict, cast

import numpy as np
from chat_engine.common.handler_base import HandlerDataInfo
from chat_engine.contexts.handler_context import HandlerContext
from chat_engine.data_models.chat_data.chat_data_model import ChatData
from chat_engine.data_models.chat_data_type import ChatDataType
from chat_engine.data_models.chat_signal import ChatSignal
from chat_engine.data_models.chat_signal_type import ChatSignalSourceType, ChatSignalType
from chat_engine.data_models.runtime_data.data_bundle import DataBundle
from engine_utils.general_slicer import slice_data
from handlers.asr.sensevoice import asr_handler_sensevoice as _upstream_asr
from loguru import logger

_EMPTY_ASR_EVENT = "asr_empty_result"


class HandlerASREmptySignal(_upstream_asr.HandlerASR):
    def handle(
        self,
        context: HandlerContext,
        inputs: ChatData,
        output_definitions: Dict[ChatDataType, HandlerDataInfo],
    ) -> None:
        if inputs.type != ChatDataType.HUMAN_AUDIO:
            return

        output_definition = output_definitions.get(ChatDataType.HUMAN_TEXT).definition
        asr_context = cast(_upstream_asr.ASRContext, context)
        audio = inputs.data.get_main_data()
        if audio is not None:
            audio = audio.squeeze()
            logger.info("audio in")
            for audio_segment in slice_data(asr_context.audio_slice_context, audio):
                if audio_segment is None or audio_segment.shape[0] == 0:
                    continue
                asr_context.output_audios.append(audio_segment)

        if not inputs.is_last_data:
            return

        remainder_audio = asr_context.audio_slice_context.flush()
        if remainder_audio is not None and remainder_audio.shape[0] < asr_context.audio_slice_context.slice_size:
            remainder_audio = np.concatenate(
                [
                    remainder_audio,
                    np.zeros(
                        shape=(asr_context.audio_slice_context.slice_size - remainder_audio.shape[0],)
                    ),
                ]
            )
            asr_context.output_audios.append(remainder_audio)
        output_audio = np.concatenate(asr_context.output_audios)
        if asr_context.audio_dump_file is not None:
            logger.info("dump audio")
            asr_context.audio_dump_file.write(output_audio.tobytes())

        result = self.model.generate(input=output_audio, batch_size_s=10)
        logger.info(result)
        asr_context.output_audios.clear()
        output_text = re.sub(r"<\|.*?\|>", "", result[0]["text"])
        if not output_text:
            logger.info("SenseVoice returned no text; notifying VAD")
            if inputs.stream_id is not None:
                asr_context.emit_signal(
                    ChatSignal(
                        type=ChatSignalType.ENVIRONMENT_EVENT,
                        source_type=ChatSignalSourceType.HANDLER,
                        related_stream=inputs.stream_id,
                        signal_data={"event": _EMPTY_ASR_EVENT},
                    )
                )
            return

        output = DataBundle(output_definition)
        output.set_main_data(output_text)
        asr_context.submit_data(output, finish_stream=True)
