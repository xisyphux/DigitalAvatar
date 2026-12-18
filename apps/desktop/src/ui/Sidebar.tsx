import {
  Ellipsis,
  Images,
  MessageSquareText,
  PanelLeftClose,
  PanelLeftOpen,
  Pencil,
  Pin,
  PinOff,
  ScanFace,
  Search,
  Settings,
  Sparkles,
  SquarePen,
  Trash2,
  X,
} from "lucide-react";
import { useEffect, useMemo, useRef, useState, type CSSProperties, type ReactNode } from "react";
import { groupConversations, searchConversations, type Conversation } from "../lib/conversations.js";

export type SidebarSheet = "transcript" | "skills" | "album" | "settings";

interface Props {
  collapsed: boolean;
  onToggleCollapsed(): void;
  activeSheet: SidebarSheet | null;
  onOpenSheet(sheet: SidebarSheet): void;
  enabledSkills: number;
  serverLabel: string;
  conversations: Conversation[];
  activeConversationId: string | null;
  /** A call is in progress: it keeps recording into the active conversation. */
  locked: boolean;
  onNewConversation(): void;
  onSelectConversation(id: string): void;
  onRenameConversation(id: string, title: string): void;
  onPinConversation(id: string, pinned: boolean): void;
  onDeleteConversation(id: string): void;
}

const MOD = typeof navigator !== "undefined" && /Mac/.test(navigator.userAgent) ? "⌘" : "Ctrl+";
const LOCKED_HINT = "通话中不能切换对话，先结束通话";

function NavItem({ icon, label, active, disabled, badge, title, onClick }: {
  icon: ReactNode;
  label: string;
  active?: boolean;
  disabled?: boolean;
  badge?: number;
  title?: string;
  onClick(): void;
}) {
  return (
    <button
      type="button"
      className={`sidebar-item${active ? " active" : ""}`}
      onClick={onClick}
      disabled={disabled}
      aria-label={label}
      aria-current={active ? "true" : undefined}
      title={title ?? label}
    >
      <span className="sidebar-item-icon">{icon}</span>
      <span className="sidebar-item-label">{label}</span>
      {badge !== undefined && badge > 0 && <span className="sidebar-badge">{badge}</span>}
    </button>
  );
}

interface MenuState {
  id: string;
  style: CSSProperties;
}

/** ChatGPT-style collapsible sidebar: new chat, search, tools, saved conversations and settings. */
export function Sidebar({
  collapsed, onToggleCollapsed, activeSheet, onOpenSheet, enabledSkills, serverLabel, conversations,
  activeConversationId, locked, onNewConversation, onSelectConversation, onRenameConversation, onPinConversation,
  onDeleteConversation,
}: Props) {
  const [searchOpen, setSearchOpen] = useState(false);
  const [query, setQuery] = useState("");
  const [menu, setMenu] = useState<MenuState | null>(null);
  const [renaming, setRenaming] = useState<{ id: string; title: string } | null>(null);
  const menuRef = useRef<HTMLDivElement>(null);
  const searchRef = useRef<HTMLInputElement>(null);

  const searching = searchOpen && query.trim() !== "";
  const groups = useMemo(
    () => (searching
      ? [{ label: "搜索结果", items: searchConversations(conversations, query) }]
      : groupConversations(conversations, Date.now())),
    [conversations, query, searching],
  );

  useEffect(() => {
    if (!menu) return;
    const close = (event: Event) => {
      const target = event.target;
      if (target instanceof Node && menuRef.current?.contains(target)) return;
      // The anchor's own click toggles the menu closed.
      if (event.type === "pointerdown" && target instanceof Element && target.closest(".conv-more[aria-expanded='true']")) return;
      setMenu(null);
    };
    document.addEventListener("pointerdown", close, true);
    document.addEventListener("scroll", close, true);
    window.addEventListener("resize", close);
    return () => {
      document.removeEventListener("pointerdown", close, true);
      document.removeEventListener("scroll", close, true);
      window.removeEventListener("resize", close);
    };
  }, [menu]);

  useEffect(() => {
    if (collapsed) setMenu(null);
  }, [collapsed]);

  useEffect(() => {
    if (searchOpen && !collapsed) searchRef.current?.focus();
  }, [searchOpen, collapsed]);

  const openSearch = () => {
    if (collapsed) onToggleCollapsed();
    setSearchOpen(true);
    searchRef.current?.focus();
  };
  const closeSearch = () => {
    setSearchOpen(false);
    setQuery("");
  };

  const openMenu = (id: string, anchor: HTMLElement) => {
    if (menu?.id === id) {
      setMenu(null);
      return;
    }
    const rect = anchor.getBoundingClientRect();
    const below = rect.bottom + 150 < window.innerHeight;
    setMenu({
      id,
      style: below
        ? { top: rect.bottom + 4, left: Math.max(8, rect.right - 168) }
        : { bottom: window.innerHeight - rect.top + 4, left: Math.max(8, rect.right - 168) },
    });
  };

  const commitRename = () => {
    if (renaming) onRenameConversation(renaming.id, renaming.title);
    setRenaming(null);
  };

  const menuConversation = menu ? conversations.find((c) => c.id === menu.id) : undefined;

  return (
    <aside className={`sidebar${collapsed ? " collapsed" : ""}`} aria-label="侧边栏">
      <div className="sidebar-panel">
        <div className="sidebar-chrome" />
        <header className="sidebar-header">
          <div className="sidebar-brand">
            <span className="sidebar-logo" aria-hidden="true">
              <ScanFace size={18} />
            </span>
            <span className="sidebar-brand-text">
              <strong>DigitalAvatar</strong>
              <small>写实数字人</small>
            </span>
          </div>
          <button
            type="button"
            className="sidebar-toggle"
            onClick={onToggleCollapsed}
            aria-expanded={!collapsed}
            aria-label={collapsed ? "展开侧边栏" : "收起侧边栏"}
            title={`${collapsed ? "展开侧边栏" : "收起侧边栏"}（${MOD}Shift+S）`}
          >
            {collapsed ? <PanelLeftOpen size={18} /> : <PanelLeftClose size={18} />}
          </button>
        </header>

        <nav className="sidebar-nav" aria-label="功能">
          <NavItem
            icon={<SquarePen size={18} />}
            label="新对话"
            disabled={locked}
            title={locked ? LOCKED_HINT : `新对话（${MOD}Shift+O）`}
            onClick={onNewConversation}
          />
          <NavItem icon={<Search size={18} />} label="搜索对话" active={searchOpen && !collapsed} onClick={openSearch} />
          <div className="sidebar-section">工具</div>
          <NavItem
            icon={<MessageSquareText size={18} />}
            label="对话记录"
            active={activeSheet === "transcript"}
            onClick={() => onOpenSheet("transcript")}
          />
          <NavItem
            icon={<Sparkles size={18} />}
            label="技能"
            title={`技能（已启用 ${enabledSkills} 个）`}
            badge={enabledSkills}
            active={activeSheet === "skills"}
            onClick={() => onOpenSheet("skills")}
          />
          <NavItem icon={<Images size={18} />} label="相册" active={activeSheet === "album"} onClick={() => onOpenSheet("album")} />
        </nav>

        <div className="sidebar-history" hidden={collapsed}>
          {searchOpen && (
            <div className="sidebar-search">
              <Search size={15} />
              <input
                ref={searchRef}
                value={query}
                onChange={(e) => setQuery(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === "Escape") {
                    e.stopPropagation();
                    closeSearch();
                  }
                }}
                placeholder="搜索对话"
                aria-label="搜索对话"
                spellCheck={false}
              />
              <button type="button" onClick={closeSearch} aria-label="关闭搜索" title="关闭搜索">
                <X size={14} />
              </button>
            </div>
          )}
          {conversations.length === 0 && !searching && (
            <p className="sidebar-empty">开始通话后，对话会自动保存在这里；选中一个对话再开始通话即可接着聊。</p>
          )}
          {searching && groups[0]?.items.length === 0 && <p className="sidebar-empty">没有匹配的对话</p>}
          {groups.map((group) => group.items.length > 0 && (
            <section key={group.label} className="sidebar-group" aria-label={group.label}>
              <h3 className="sidebar-section">{group.label}</h3>
              <ul>
                {group.items.map((c) => {
                  const active = c.id === activeConversationId;
                  const blocked = locked && !active;
                  return (
                    <li key={c.id} className={`conv-item${active ? " active" : ""}${menu?.id === c.id ? " menu-open" : ""}`}>
                      {renaming?.id === c.id ? (
                        <input
                          className="conv-rename"
                          value={renaming.title}
                          autoFocus
                          onFocus={(e) => e.currentTarget.select()}
                          onChange={(e) => setRenaming({ id: c.id, title: e.target.value })}
                          onBlur={commitRename}
                          onKeyDown={(e) => {
                            if (e.key === "Enter") commitRename();
                            else if (e.key === "Escape") {
                              e.stopPropagation();
                              setRenaming(null);
                            }
                          }}
                          aria-label="对话名称"
                        />
                      ) : (
                        <button
                          type="button"
                          className="conv-title"
                          onClick={() => onSelectConversation(c.id)}
                          onDoubleClick={() => setRenaming({ id: c.id, title: c.title })}
                          disabled={blocked}
                          aria-current={active ? "true" : undefined}
                          title={blocked ? LOCKED_HINT : c.title}
                        >
                          {active && locked && <span className="conv-live" aria-label="通话中" />}
                          <span className="conv-title-text">{c.title}</span>
                        </button>
                      )}
                      <button
                        type="button"
                        className="conv-more"
                        aria-label={`对话选项：${c.title}`}
                        aria-haspopup="menu"
                        aria-expanded={menu?.id === c.id}
                        title="更多"
                        onClick={(e) => openMenu(c.id, e.currentTarget)}
                      >
                        <Ellipsis size={16} />
                      </button>
                    </li>
                  );
                })}
              </ul>
            </section>
          ))}
        </div>
        {collapsed && <div className="sidebar-spacer" />}

        <footer className="sidebar-footer">
          <button
            type="button"
            className={`sidebar-account${activeSheet === "settings" ? " active" : ""}`}
            onClick={() => onOpenSheet("settings")}
            aria-label="设置"
            title={`设置 · ${serverLabel}`}
          >
            <span className="sidebar-avatar" aria-hidden="true">
              <Settings size={16} />
            </span>
            <span className="sidebar-account-text">
              <strong>设置</strong>
              <small>{serverLabel}</small>
            </span>
          </button>
        </footer>
      </div>

      {menu && menuConversation && (
        <div
          ref={menuRef}
          className="conv-menu"
          role="menu"
          aria-label={`对话选项：${menuConversation.title}`}
          style={menu.style}
          onKeyDown={(e) => {
            if (e.key === "Escape") {
              e.stopPropagation();
              setMenu(null);
            }
          }}
        >
          <button
            type="button"
            role="menuitem"
            autoFocus
            onClick={() => {
              setRenaming({ id: menuConversation.id, title: menuConversation.title });
              setMenu(null);
            }}
          >
            <Pencil size={15} /> 重命名
          </button>
          <button
            type="button"
            role="menuitem"
            onClick={() => {
              onPinConversation(menuConversation.id, !menuConversation.pinned);
              setMenu(null);
            }}
          >
            {menuConversation.pinned ? <PinOff size={15} /> : <Pin size={15} />}
            {menuConversation.pinned ? "取消置顶" : "置顶"}
          </button>
          <button
            type="button"
            role="menuitem"
            className="danger"
            disabled={locked && menuConversation.id === activeConversationId}
            title={locked && menuConversation.id === activeConversationId ? "通话中不能删除当前对话" : undefined}
            onClick={() => {
              onDeleteConversation(menuConversation.id);
              setMenu(null);
            }}
          >
            <Trash2 size={15} /> 删除
          </button>
        </div>
      )}
    </aside>
  );
}
