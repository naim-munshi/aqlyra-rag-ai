"use client";

import Link from "next/link";
import {
  BookOpen,
  FilePlus2,
  FileText,
  GraduationCap,
  LogIn,
  MessageSquareText,
  Plus,
} from "lucide-react";

const privateFeatures = [
  { name: "Knowledge", icon: BookOpen },
  { name: "Documents", icon: FileText },
  { name: "AI Files", icon: FilePlus2 },
  { name: "Study Abroad", icon: GraduationCap },
] as const;

export type PrivateGuestFeature = (typeof privateFeatures)[number]["name"];

type Props = {
  onNewChat: () => void;
  onConverse: () => void;
  onPrivateFeature: (feature: PrivateGuestFeature) => void;
  working: boolean;
};

const itemClass = "flex h-10 shrink-0 items-center gap-2 whitespace-nowrap rounded-xl px-3 text-sm text-[var(--aq-muted)] transition hover:bg-[var(--aq-card)] hover:text-[var(--aq-text)] focus-visible:outline-2 focus-visible:outline-[var(--aq-blue)] md:w-full";

export function GuestWorkspaceNavigation({ onNewChat, onConverse, onPrivateFeature, working }: Props) {
  return (
    <aside className="min-w-0 border-b border-[var(--aq-border)] bg-[var(--aq-bg-deep)] md:flex md:w-[228px] md:shrink-0 md:flex-col md:border-r md:border-b-0">
      <nav aria-label="Aqlyra workspace" className="aq-scrollbar flex items-center gap-1 overflow-x-auto px-3 py-2 md:sticky md:top-0 md:flex-col md:items-stretch md:gap-2 md:px-4 md:py-5">
        <button type="button" disabled={working} onClick={onNewChat}
          className={`${itemClass} font-semibold disabled:opacity-50 md:bg-[var(--aq-control)]`}>
          <Plus size={17} aria-hidden="true" /> New chat
        </button>
        <button type="button" aria-current="page" onClick={onConverse}
          className={`${itemClass} bg-[var(--aq-blue-muted)] font-semibold !text-[var(--aq-text)]`}>
          <MessageSquareText size={17} aria-hidden="true" /> Converse
        </button>
        {privateFeatures.map(({ name, icon: Icon }) => (
          <button key={name} type="button" aria-haspopup="dialog"
            onClick={() => onPrivateFeature(name)} className={itemClass}>
            <Icon size={17} aria-hidden="true" /> {name}
          </button>
        ))}
      </nav>
      <div className="hidden md:sticky md:bottom-0 md:mt-auto md:block md:border-t md:border-[var(--aq-border)] md:bg-[var(--aq-bg-deep)] md:px-4 md:py-3">
        <Link href="/login" prefetch={false} className={`${itemClass} font-semibold`}>
          <LogIn size={17} aria-hidden="true" /> Sign in
        </Link>
      </div>
    </aside>
  );
}
