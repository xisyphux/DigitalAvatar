/** Edge TTS voices the avatar engine accepts per photo; labels describe the stock voice, not a real person. */
export const VOICES = [
  { id: "zh-CN-XiaoxiaoNeural", label: "晓晓 · 温暖女声" },
  { id: "zh-CN-XiaoyiNeural", label: "晓伊 · 活泼女声" },
  { id: "zh-CN-YunxiaNeural", label: "云夏 · 少年音" },
  { id: "zh-CN-YunxiNeural", label: "云希 · 阳光男声" },
  { id: "zh-CN-YunjianNeural", label: "云健 · 浑厚男声" },
  { id: "zh-CN-YunyangNeural", label: "云扬 · 播音男声" },
  { id: "zh-CN-liaoning-XiaobeiNeural", label: "晓北 · 东北话" },
  { id: "zh-CN-shaanxi-XiaoniNeural", label: "晓妮 · 陕西话" },
  { id: "zh-HK-HiuMaanNeural", label: "曉曼 · 粤语女声" },
  { id: "zh-HK-WanLungNeural", label: "雲龍 · 粤语男声" },
  { id: "zh-TW-HsiaoChenNeural", label: "曉臻 · 台湾女声" },
  { id: "zh-TW-HsiaoYuNeural", label: "曉雨 · 台湾女声（舒缓）" },
] as const;

export type VoiceId = (typeof VOICES)[number]["id"];

export const RATE_RANGE = { min: -50, max: 100, step: 5 } as const;
export const PITCH_RANGE = { min: -30, max: 30, step: 2 } as const;

/** `voice` undefined means automatic: the server default for people, its animal voice for animals. */
export interface VoiceSettings {
  readonly voice?: VoiceId;
  /** Percent relative to the voice's normal speed; 0 keeps the server setting. */
  readonly rate: number;
  /** Hertz relative to the voice's normal pitch; 0 keeps the server setting. */
  readonly pitch: number;
}

export const AUTO_VOICE: VoiceSettings = { rate: 0, pitch: 0 };

export interface VoiceParams {
  readonly voice?: string;
  readonly rate?: string;
  readonly pitch?: string;
}

const VOICE_IDS: ReadonlySet<string> = new Set(VOICES.map((voice) => voice.id));

function inRange(value: unknown, range: { min: number; max: number }): value is number {
  return typeof value === "number" && Number.isInteger(value) && value >= range.min && value <= range.max;
}

function signed(value: number): string {
  return value < 0 ? String(value) : `+${value}`;
}

export function isVoiceId(value: unknown): value is VoiceId {
  return typeof value === "string" && VOICE_IDS.has(value);
}

/** A stored or edited value, or undefined when it is missing, from an older build, or out of range. */
export function validVoiceSettings(value: unknown): VoiceSettings | undefined {
  if (!value || typeof value !== "object") return undefined;
  const { voice, rate, pitch } = value as Record<string, unknown>;
  if ((voice !== undefined && !isVoiceId(voice)) || !inRange(rate, RATE_RANGE) || !inRange(pitch, PITCH_RANGE)) {
    return undefined;
  }
  return voice === undefined ? { rate, pitch } : { voice, rate, pitch };
}

export function sameVoice(left: VoiceSettings, right: VoiceSettings): boolean {
  return left.voice === right.voice && left.rate === right.rate && left.pitch === right.pitch;
}

/** Query values for the orchestrator; automatic and zero settings are omitted so server defaults apply. */
export function voiceParams(settings: VoiceSettings): VoiceParams {
  return {
    ...(settings.voice && { voice: settings.voice }),
    ...(settings.rate !== 0 && { rate: `${signed(settings.rate)}%` }),
    ...(settings.pitch !== 0 && { pitch: `${signed(settings.pitch)}Hz` }),
  };
}

export function rateLabel(rate: number): string {
  return rate === 0 ? "默认" : `${signed(rate)}%`;
}

export function pitchLabel(pitch: number): string {
  return pitch === 0 ? "默认" : `${signed(pitch)} Hz`;
}
