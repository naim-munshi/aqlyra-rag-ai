import type { Metadata } from "next";
import Link from "next/link";

const description = "Learn how to use Aqlyra's AI conversation, document search, grounded citations and file tools, with guidance on privacy and model limitations.";

export const metadata: Metadata = {
  title: "Help and Knowledge Workspace Guide",
  description,
  alternates: { canonical: "https://aqlyra-ai.vercel.app/help" },
  robots: { index: true, follow: true },
  openGraph: {
    type: "website",
    url: "https://aqlyra-ai.vercel.app/help",
    siteName: "Aqlyra",
    title: "Aqlyra Help — AI Knowledge Workspace Guide",
    description,
  },
  twitter: { card: "summary", title: "Aqlyra Help", description },
};

const topics = [
  {
    heading: "Converse and Knowledge",
    text: "Converse is for general AI conversation. Knowledge answers from your selected indexed documents. Verified sources may be cited, and unsupported document questions can be refused.",
  },
  {
    heading: "Upload and search your documents",
    text: "Use Documents in the workspace to upload supported PDF, Word, PowerPoint, Excel, text and image files. Allow processing to finish before selecting them in Knowledge.",
  },
  {
    heading: "AI Files",
    text: "Create real Word, Excel, PowerPoint, PDF or Markdown files. Download, edit the underlying text or save a new version. You must opt in before selected private-document excerpts are shared with a configured AI provider.",
  },
  {
    heading: "Privacy and safety",
    text: "Your documents are account-scoped. To generate answers, Aqlyra may send your question, relevant chat context, or excerpts from selected documents to its AI provider. Groq is the primary provider; when the Cloudflare Workers AI fallback is enabled, it may process the same relevant inputs if Groq reaches a rate limit. Avoid submitting passwords or other secrets. Treat AI output as research assistance, not professional advice.",
  },
];

export default function HelpPage() {
  return (
    <main className="min-h-screen bg-[var(--aq-bg)] px-5 py-8 text-[var(--aq-text)] sm:px-8">
      <div className="mx-auto max-w-3xl">
        <Link href="/" className="text-sm text-[var(--aq-blue)] hover:underline">
          Back to Aqlyra
        </Link>
        <Link href="/how-it-works" className="ml-5 text-sm text-[var(--aq-blue)] hover:underline">
          How RAG works
        </Link>
        <h1 className="mt-5 text-3xl font-bold">Aqlyra Help</h1>
        <p className="mt-3 text-sm leading-7 text-[var(--aq-muted)]">
          Getting started with your private AI workspace. Features that require
          a live AI provider may be unavailable in demo or local test mode.
        </p>
        <div className="mt-7 space-y-4">
          {topics.map((topic) => (
            <section
              key={topic.heading}
              className="rounded-2xl border border-[var(--aq-border)] bg-[var(--aq-panel)] p-5"
            >
              <h2 className="font-semibold">{topic.heading}</h2>
              <p className="mt-2 text-sm leading-7 text-[var(--aq-muted)]">
                {topic.text}
              </p>
            </section>
          ))}
        </div>
        <p className="mt-7 text-sm text-[var(--aq-muted)]">
          Aqlyra is under active development. Paid subscriptions are not available.
          For project-level technical information, see the repository documentation.
        </p>
      </div>
    </main>
  );
}
