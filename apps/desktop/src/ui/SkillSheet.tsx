import { FilePlus2, Presentation } from "lucide-react";
import { useMemo, useRef } from "react";
import { PRESENTATION_STATUS_TEXT, type PresentationView } from "../lib/presentation.js";
import type { SkillState } from "../lib/skillStore.js";
import { parseSkill, withDeckPath } from "../lib/skills.js";
import { Group, Sheet, Toggle } from "./Sheet.js";

interface Props {
  skill: SkillState;
  onSkill(next: SkillState): void;
  /** Absolute path of a picked file (Electron only). */
  pathForFile?: (file: File) => string;
  presentation: PresentationView | null;
  canStart: boolean;
  onStart(): void;
  onClose(): void;
}

export function SkillSheet({ skill, onSkill, pathForFile, presentation, canStart, onStart, onClose }: Props) {
  const parsed = useMemo(() => parseSkill(skill.text), [skill.text]);
  const picker = useRef<HTMLInputElement>(null);
  const ready = skill.enabled && parsed.ok && parsed.paths.length > 0;

  return (
    <Sheet
      title="技能 · PPT 讲解"
      onClose={onClose}
      className="skill-sheet"
      footer={
        <div className="skill-footer">
          <button type="button" className="album-button primary" disabled={!ready || !canStart} onClick={onStart}>
            <Presentation size={16} /> 开始讲解
          </button>
          <span className="skill-footer-note">
            {!canStart ? "先开始对话，再让数字人讲解" : ready ? "也可以直接说「讲解一下这份 PPT」" : "先写好技能并填上 PPT 路径"}
          </span>
        </div>
      }
    >
      <Group footer="技能只保存在本机。启用后，对话时会发送给服务器上的大模型；只有技能里写明的 .pptx 才会在模型请求时上传。">
        <Toggle label="启用技能" checked={skill.enabled} onChange={(enabled) => onSkill({ ...skill, enabled })} />
      </Group>

      <Group title="技能文档（SKILL.md）">
        <textarea
          className="skill-editor"
          value={skill.text}
          spellCheck={false}
          onChange={(e) => onSkill({ ...skill, text: e.target.value })}
          aria-label="技能文档"
        />
      </Group>
      <div className={`skill-status${parsed.ok ? "" : " warn-text"}`} role="status">
        {parsed.ok ? `技能「${parsed.skill.name}」：${parsed.skill.description}` : `格式问题：${parsed.error}`}
      </div>

      <Group
        title="PPT 文件"
        footer={pathForFile ? "只支持 .pptx。路径也可以直接写在技能文档里。" : "浏览器版不能读取本地文件，请使用桌面版。"}
      >
        {parsed.paths.length === 0 && <div className="row"><span className="row-label warn-text">技能里还没有 .pptx 路径</span></div>}
        {parsed.paths.map((path) => (
          <div key={path} className="row skill-path"><span className="row-label" title={path}>{path}</span></div>
        ))}
        {pathForFile && (
          <div className="row">
            <button type="button" className="link-button" onClick={() => picker.current?.click()}>
              <FilePlus2 size={15} /> 插入 PPT 文件…
            </button>
            <input
              ref={picker}
              type="file"
              accept=".pptx,application/vnd.openxmlformats-officedocument.presentationml.presentation"
              hidden
              onChange={(e) => {
                const file = e.currentTarget.files?.[0];
                e.currentTarget.value = "";
                const path = file ? pathForFile(file) : "";
                if (path) onSkill({ ...skill, text: withDeckPath(skill.text, path) });
              }}
            />
          </div>
        )}
      </Group>

      {presentation && (
        <Group title="当前讲解">
          <div className="row">
            <span className="row-label">{presentation.title || presentation.fileName || "PPT"}</span>
            <span className="row-value">
              {PRESENTATION_STATUS_TEXT[presentation.status]}
              {presentation.currentSlide ? ` · 第 ${presentation.currentSlide}/${presentation.slideCount} 页` : ""}
            </span>
          </div>
          {presentation.message && <div className="row"><span className="row-label warn-text">{presentation.message}</span></div>}
        </Group>
      )}
    </Sheet>
  );
}
