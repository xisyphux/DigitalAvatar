import { ChevronLeft, FilePlus2, FileUp, FolderOpen, Plus, Presentation, Trash2 } from "lucide-react";
import { useMemo, useRef, useState } from "react";
import { PRESENTATION_STATUS_TEXT, type PresentationView } from "../lib/presentation.js";
import { checkSkillSave, enabledSkills, MAX_ENABLED_SKILLS, NEW_SKILL_TEXT } from "../lib/skillStore.js";
import { parseSkill, withDeckPath } from "../lib/skills.js";
import { Group, Sheet } from "./Sheet.js";
import type { SkillLibrary } from "./useSkillLibrary.js";

/** Skill being edited; kept by the app so closing the sheet does not lose it. */
export interface SkillDraft {
  /** `null` for a new or imported skill. */
  originalName: string | null;
  text: string;
}

interface Props {
  library: SkillLibrary;
  draft: SkillDraft | null;
  onDraft(draft: SkillDraft | null): void;
  /** Asks before deleting (the whole skill folder goes). */
  onDelete(name: string): void;
  /** Absolute path of a picked file (Electron only). */
  pathForFile?: (file: File) => string;
  presentation: PresentationView | null;
  canStart: boolean;
  onStart(): void;
  onClose(): void;
}

export function SkillSheet({ library, draft, onDraft, onDelete, pathForFile, presentation, canStart, onStart, onClose }: Props) {
  const [notice, setNotice] = useState<string | null>(null);
  const [saveError, setSaveError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const importer = useRef<HTMLInputElement>(null);
  const picker = useRef<HTMLInputElement>(null);

  const enabled = useMemo(() => enabledSkills(library.skills), [library.skills]);
  const ready = enabled.some((s) => parseSkill(s.text).paths.length > 0);
  const saved = draft?.originalName ? library.skills.find((s) => s.name === draft.originalName) : undefined;
  const parsed = useMemo(() => (draft ? parseSkill(draft.text) : null), [draft]);
  const check = draft ? checkSkillSave(library.skills, draft.text, draft.originalName) : null;
  const dirty = draft !== null && (draft.originalName === null || saved?.text !== draft.text);

  const edit = (next: SkillDraft | null) => {
    setSaveError(null);
    setNotice(null);
    library.clearError();
    onDraft(next);
  };

  const save = async () => {
    if (!draft || saving) return;
    setSaving(true);
    const result = await library.save(draft.text, draft.originalName);
    setSaving(false);
    if (!result.ok) {
      setSaveError(result.error);
      return;
    }
    onDraft(null);
    setSaveError(null);
    setNotice(`已保存技能「${result.skill.name}」`);
  };

  const footer = (
    <div className="skill-footer">
      <button type="button" className="album-button primary" disabled={!ready || !canStart} onClick={onStart}>
        <Presentation size={16} /> 开始讲解
      </button>
      <span className="skill-footer-note">
        {!canStart ? "先开始对话，再让数字人讲解" : ready ? "也可以直接说「讲解一下这份 PPT」" : "先在启用的技能里写上 PPT 路径"}
      </span>
    </div>
  );

  if (draft && parsed) {
    return (
      <Sheet title={draft.originalName ? "编辑技能" : "新建技能"} onClose={onClose} className="skill-sheet" footer={footer}>
        <div className="skill-editor-bar">
          <button type="button" className="link-button" onClick={() => edit(null)}>
            <ChevronLeft size={16} /> {dirty ? "放弃更改" : "技能库"}
          </button>
          <span className="skill-editor-actions">
            {draft.originalName && (
              <button type="button" className="album-button danger" onClick={() => onDelete(draft.originalName!)}>
                <Trash2 size={15} /> 删除
              </button>
            )}
            <button
              type="button"
              className="album-button primary skill-save"
              disabled={!dirty || !check?.ok || saving}
              onClick={() => void save()}
            >
              {saving ? "保存中…" : "保存"}
            </button>
          </span>
        </div>

        <Group title="技能文档（SKILL.md）">
          <textarea
            className="skill-editor"
            value={draft.text}
            spellCheck={false}
            onChange={(e) => {
              setSaveError(null);
              onDraft({ ...draft, text: e.target.value });
            }}
            aria-label="技能文档"
          />
        </Group>
        <div className={`skill-status${parsed.ok && check?.ok && !saveError ? "" : " warn-text"}`} role="status">
          {saveError ?? (!parsed.ok
            ? `格式问题：${parsed.error}`
            : !check?.ok
              ? check?.error
              : `技能「${parsed.skill.name}」：${parsed.skill.description}${dirty ? "（未保存）" : ""}`)}
        </div>

        <Group
          title="PPT 文件"
          footer={pathForFile ? "只支持 .pptx。路径也可以直接写在技能文档里。" : "浏览器版不能读取本地文件，请使用桌面版。"}
        >
          {parsed.paths.length === 0 && <div className="row"><span className="row-label">这个技能里没有 .pptx 路径</span></div>}
          {parsed.paths.map((path) => (
            <div key={path} className="row skill-path"><span className="row-label" title={path}><bdi dir="ltr">{path}</bdi></span></div>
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
                  if (path) onDraft({ ...draft, text: withDeckPath(draft.text, path) });
                }}
              />
            </div>
          )}
        </Group>
      </Sheet>
    );
  }

  return (
    <Sheet title="技能" onClose={onClose} className="skill-sheet" footer={footer}>
      <div className="skill-toolbar">
        <button type="button" className="album-button" onClick={() => edit({ originalName: null, text: NEW_SKILL_TEXT })}>
          <Plus size={15} /> 新建技能
        </button>
        <button type="button" className="album-button" onClick={() => importer.current?.click()}>
          <FileUp size={15} /> 导入 SKILL.md…
        </button>
        {library.reveal && (
          <button
            type="button"
            className="album-button skill-reveal"
            onClick={library.reveal}
            aria-label="打开技能文件夹"
            title={`打开技能文件夹：${library.location ?? ""}`}
          >
            <FolderOpen size={15} />
          </button>
        )}
        <input
          ref={importer}
          type="file"
          accept=".md,text/markdown,text/plain"
          hidden
          onChange={(e) => {
            const file = e.currentTarget.files?.[0];
            e.currentTarget.value = "";
            if (!file) return;
            if (file.size > 64 * 1024) {
              setNotice("文件太大，SKILL.md 不能超过 64 KB");
              return;
            }
            void file.text().then((text) => edit({ originalName: null, text }));
          }}
        />
      </div>
      {(notice || library.error) && (
        <div className={`skill-status${library.error ? " warn-text" : ""}`} role="status">
          {library.error ?? notice}
        </div>
      )}

      <Group
        title={`技能库 · 已启用 ${enabled.length}/${MAX_ENABLED_SKILLS}`}
        footer={
          <>
            每个技能是一个 SKILL.md（开头写 name 和 description）。启用的技能会在通话时发给服务器上的大模型，由它按
            description 判断何时使用；只有启用技能里写明的 .pptx 才会在模型请求时上传。
            {library.location && <code className="skill-location">{library.location}/&lt;name&gt;/SKILL.md</code>}
          </>
        }
      >
        {!library.loaded && !library.error && <div className="row"><span className="row-label">正在读取…</span></div>}
        {library.loaded && library.skills.length === 0 && (
          <div className="row"><span className="row-label">还没有技能，点「新建技能」开始。</span></div>
        )}
        {library.skills.map((skill) => {
          const info = parseSkill(skill.text);
          return (
            <div key={skill.name} className="row skill-item" data-skill={skill.name}>
              <button
                type="button"
                className="skill-open"
                onClick={() => edit({ originalName: skill.name, text: skill.text })}
                title="编辑"
              >
                <span className="skill-name">{skill.name}</span>
                <span className={`skill-description${info.ok ? "" : " warn-text"}`}>
                  {info.ok ? info.skill.description : `格式问题：${info.error}（不会发送）`}
                </span>
              </button>
              <input
                type="checkbox"
                role="switch"
                className="switch"
                checked={skill.enabled}
                onChange={(e) => {
                  setNotice(null);
                  library.clearError();
                  void library.setEnabled(skill.name, e.target.checked);
                }}
                aria-label={`启用技能 ${skill.name}`}
              />
            </div>
          );
        })}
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
