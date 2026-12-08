"""Part D — text-to-speech for questions and the confirmation read-back.

Synthesizes MP3 in memory with Azure AI Speech neural voices. The browser plays the
returned bytes, so nothing is written to disk.
"""

import os

import azure.cognitiveservices.speech as speechsdk

VOICE = "en-US-JennyNeural"
MAX_CHARS = 1000  # The form's questions and confirmation are far shorter than this.


class SynthesisError(Exception):
    """The Speech service could not synthesize the text (maps to HTTP 500)."""


def synthesize(text: str) -> bytes:
    """Return MP3 audio bytes for the text."""
    config = speechsdk.SpeechConfig(
        subscription=os.environ["AZURE_SPEECH_KEY"],
        region=os.environ["AZURE_SPEECH_REGION"],
    )
    config.speech_synthesis_voice_name = VOICE
    config.set_speech_synthesis_output_format(
        speechsdk.SpeechSynthesisOutputFormat.Audio16Khz32KBitRateMonoMp3
    )
    # audio_config=None keeps the output in the result instead of playing it on a speaker.
    synthesizer = speechsdk.SpeechSynthesizer(speech_config=config, audio_config=None)
    result = synthesizer.speak_text_async(text).get()

    if result.reason != speechsdk.ResultReason.SynthesizingAudioCompleted:
        details = speechsdk.SpeechSynthesisCancellationDetails.from_result(result)
        raise SynthesisError(details.error_details or "speech synthesis was canceled")
    return result.audio_data
