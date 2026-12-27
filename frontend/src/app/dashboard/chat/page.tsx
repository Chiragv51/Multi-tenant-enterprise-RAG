"use client";

import React, { useEffect, useRef, useState } from "react";
import Link from "next/link";
import {
  Send,
  Sparkles,
  FileText,
  AlertCircle,
  BookOpen,
  X,
  Loader2,
  ShieldAlert,
} from "lucide-react";
import { DashboardShell } from "@/components/DashboardShell";
import { useAuth } from "@/context/AuthContext";
import { ApiError, listDocuments, streamAsk } from "@/lib/api";
import type { AskDonePayload, CitationItem, DocumentItem } from "@/lib/types";

interface ChatMessage {
  id: string;
  role: "user" | "assistant";
  content: string;
  citations?: CitationItem[];
  meta?: AskDonePayload;
  abstained?: boolean;
  error?: string;
}

export default function ChatPage() {
  const { token } = useAuth();
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [input, setInput] = useState("");
  const [streaming, setStreaming] = useState(false);
  const [topK, setTopK] = useState(5);
  const [rerank, setRerank] = useState(true);
  const [docs, setDocs] = useState<DocumentItem[]>([]);
  const [selectedDocId, setSelectedDocId] = useState<string>("");
  const [activeCitation, setActiveCitation] = useState<CitationItem | null>(
    null
  );

  const abortRef = useRef<AbortController | null>(null);
  const bottomRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    if (!token) return;
    listDocuments(token)
      .then((d) => setDocs(d.filter((item) => item.status === "indexed")))
      .catch(() => setDocs([]));
  }, [token]);

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [messages, streaming]);

  const handleSend = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!token || !input.trim() || streaming) return;

    const question = input.trim();
    setInput("");
    const userMsg: ChatMessage = {
      id: `${Date.now()}-u`,
      role: "user",
      content: question,
    };
    const assistantId = `${Date.now()}-a`;
    const assistantMsg: ChatMessage = {
      id: assistantId,
      role: "assistant",
      content: "",
      citations: [],
    };

    setMessages((prev) => [...prev, userMsg, assistantMsg]);
    setStreaming(true);

    const controller = new AbortController();
    abortRef.current = controller;

    try {
      await streamAsk(
        token,
        {
          question,
          top_k: topK,
          rerank,
          document_ids: selectedDocId ? [selectedDocId] : null,
        },
        {
          onToken: (text) => {
            setMessages((prev) =>
              prev.map((m) =>
                m.id === assistantId ? { ...m, content: m.content + text } : m
              )
            );
          },
          onCitations: (citations) => {
            setMessages((prev) =>
              prev.map((m) =>
                m.id === assistantId ? { ...m, citations } : m
              )
            );
          },
          onDone: (payload) => {
            setMessages((prev) =>
              prev.map((m) => {
                if (m.id !== assistantId) return m;
                const abstained =
                  payload.answer === null || payload.reason === "not_found";
                return {
                  ...m,
                  abstained,
                  content:
                    abstained && !m.content
                      ? "I could not find sufficient grounded evidence in your authorized documents to answer this question."
                      : m.content,
                  meta: payload,
                };
              })
            );
          },
          onError: (errText) => {
            setMessages((prev) =>
              prev.map((m) =>
                m.id === assistantId ? { ...m, error: errText } : m
              )
            );
          },
        },
        controller.signal
      );
    } catch (err) {
      if ((err as Error).name !== "AbortError") {
        const msg =
          err instanceof ApiError
            ? err.message
            : "Failed to stream response from /v1/ask.";
        setMessages((prev) =>
          prev.map((m) => (m.id === assistantId ? { ...m, error: msg } : m))
        );
      }
    } finally {
      setStreaming(false);
      abortRef.current = null;
    }
  };

  return (
    <DashboardShell>
      <div className="flex flex-col lg:flex-row gap-6 h-[calc(100vh-8.5rem)]">
        {/* Main Chat Area */}
        <div className="flex-1 flex flex-col bg-white rounded-xl border border-slate-200 shadow-xs overflow-hidden">
          {/* Controls Header */}
          <div className="px-5 py-3.5 border-b border-slate-200 flex flex-wrap items-center justify-between gap-3 bg-slate-50/70">
            <div className="flex items-center gap-2">
              <Sparkles className="w-4 h-4 text-indigo-600" />
              <h1 className="text-sm font-semibold text-slate-900">
                Grounded Enterprise AI Assistant
              </h1>
            </div>

            <div className="flex flex-wrap items-center gap-3 text-xs">
              <select
                value={selectedDocId}
                onChange={(e) => setSelectedDocId(e.target.value)}
                className="px-2.5 py-1.5 rounded-lg border border-slate-300 bg-white text-slate-700"
              >
                <option value="">All authorized documents</option>
                {docs.map((d) => (
                  <option key={d.id} value={d.id}>
                    {d.title}
                  </option>
                ))}
              </select>

              <label className="flex items-center gap-1.5 text-slate-600">
                Top-K:
                <select
                  value={topK}
                  onChange={(e) => setTopK(Number(e.target.value))}
                  className="px-2 py-1 rounded border border-slate-300 bg-white"
                >
                  <option value={3}>3</option>
                  <option value={5}>5</option>
                  <option value={8}>8</option>
                </select>
              </label>

              <label className="flex items-center gap-1.5 text-slate-600 cursor-pointer">
                <input
                  type="checkbox"
                  checked={rerank}
                  onChange={(e) => setRerank(e.target.checked)}
                  className="rounded border-slate-300 text-indigo-600"
                />
                Rerank
              </label>
            </div>
          </div>

          {/* Messages List */}
          <div className="flex-1 overflow-y-auto p-5 space-y-5">
            {messages.length === 0 ? (
              <div className="h-full flex flex-col items-center justify-center text-center max-w-md mx-auto">
                <div className="w-12 h-12 rounded-2xl bg-indigo-50 flex items-center justify-center mb-3">
                  <BookOpen className="w-6 h-6 text-indigo-600" />
                </div>
                <h2 className="text-base font-semibold text-slate-900">
                  Ask questions across your tenant knowledge base
                </h2>
                <p className="text-xs text-slate-500 mt-1.5 leading-relaxed">
                  Responses stream in real time via SSE, strictly enforce
                  document ACLs, include clickable source citations, and abstain
                  when evidence is insufficient.
                </p>
              </div>
            ) : (
              messages.map((msg) => (
                <div
                  key={msg.id}
                  className={`flex ${
                    msg.role === "user" ? "justify-end" : "justify-start"
                  }`}
                >
                  <div
                    className={`max-w-2xl rounded-2xl px-4 py-3 text-sm ${
                      msg.role === "user"
                        ? "bg-indigo-600 text-white"
                        : "bg-slate-50 border border-slate-200 text-slate-800"
                    }`}
                  >
                    {msg.abstained && (
                      <div className="mb-2 inline-flex items-center gap-1.5 px-2 py-0.5 rounded bg-amber-100 text-amber-800 text-xs font-medium">
                        <ShieldAlert className="w-3.5 h-3.5" />
                        Insufficient Evidence (Abstained)
                      </div>
                    )}

                    {msg.error ? (
                      <div className="flex items-start gap-2 text-red-600">
                        <AlertCircle className="w-4 h-4 mt-0.5 shrink-0" />
                        <span>{msg.error}</span>
                      </div>
                    ) : (
                      <p className="whitespace-pre-wrap leading-relaxed">
                        {msg.content ||
                          (streaming ? "Searching and generating..." : "")}
                      </p>
                    )}

                    {/* Clickable Source Citations */}
                    {msg.citations && msg.citations.length > 0 && (
                      <div className="mt-3 pt-3 border-t border-slate-200/80">
                        <p className="text-[11px] font-semibold uppercase tracking-wider text-slate-500 mb-2">
                          Sources ({msg.citations.length})
                        </p>
                        <div className="flex flex-wrap gap-2">
                          {msg.citations.map((cit, idx) => (
                            <button
                              key={`${cit.document_id}-${cit.chunk_id || idx}`}
                              type="button"
                              onClick={() => setActiveCitation(cit)}
                              className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg text-xs font-medium border transition cursor-pointer ${
                                activeCitation?.chunk_id === cit.chunk_id &&
                                activeCitation?.document_id === cit.document_id
                                  ? "bg-indigo-600 text-white border-indigo-600"
                                  : "bg-white text-slate-700 border-slate-300 hover:border-indigo-400 hover:text-indigo-700"
                              }`}
                            >
                              <FileText className="w-3.5 h-3.5" />
                              <span className="truncate max-w-[180px]">
                                [{idx + 1}] {cit.title}
                              </span>
                              {cit.page ? (
                                <span className="opacity-70">
                                  p.{cit.page}
                                </span>
                              ) : null}
                            </button>
                          ))}
                        </div>
                      </div>
                    )}

                    {/* Response Metadata */}
                    {msg.meta && (
                      <div className="mt-2.5 flex flex-wrap items-center gap-3 text-[11px] text-slate-400 font-mono">
                        {msg.meta.latency_ms !== undefined && (
                          <span>{Math.round(msg.meta.latency_ms)} ms</span>
                        )}
                        {msg.meta.tokens && (
                          <span>
                            {msg.meta.tokens.in} in / {msg.meta.tokens.out} out
                          </span>
                        )}
                        {msg.meta.cached && (
                          <span className="text-emerald-600 font-sans font-medium">
                            Cache Hit
                          </span>
                        )}
                      </div>
                    )}
                  </div>
                </div>
              ))
            )}
            <div ref={bottomRef} />
          </div>

          {/* Input Bar */}
          <form
            onSubmit={handleSend}
            className="p-4 border-t border-slate-200 bg-white flex items-center gap-3"
          >
            <input
              type="text"
              value={input}
              onChange={(e) => setInput(e.target.value)}
              placeholder="Ask a question about your uploaded documents..."
              disabled={streaming}
              className="flex-1 px-4 py-2.5 text-sm rounded-xl border border-slate-300 focus:outline-none focus:ring-2 focus:ring-indigo-500"
            />
            {streaming ? (
              <button
                type="button"
                onClick={() => abortRef.current?.abort()}
                className="px-4 py-2.5 rounded-xl bg-slate-200 hover:bg-slate-300 text-slate-800 text-sm font-semibold inline-flex items-center gap-2 cursor-pointer"
              >
                <Loader2 className="w-4 h-4 animate-spin" />
                Stop
              </button>
            ) : (
              <button
                type="submit"
                disabled={!input.trim()}
                className="px-4 py-2.5 rounded-xl bg-indigo-600 hover:bg-indigo-700 disabled:opacity-50 text-white text-sm font-semibold inline-flex items-center gap-2 cursor-pointer"
              >
                <Send className="w-4 h-4" />
                Send
              </button>
            )}
          </form>
        </div>

        {/* Clickable Citation Detail Drawer */}
        {activeCitation && (
          <aside className="lg:w-80 bg-white rounded-xl border border-slate-200 shadow-xs p-5 flex flex-col justify-between shrink-0">
            <div className="space-y-4">
              <div className="flex items-center justify-between">
                <h3 className="text-sm font-semibold text-slate-900">
                  Citation Details
                </h3>
                <button
                  type="button"
                  onClick={() => setActiveCitation(null)}
                  className="p-1 rounded hover:bg-slate-100 text-slate-500 cursor-pointer"
                >
                  <X className="w-4 h-4" />
                </button>
              </div>

              <div className="p-3.5 rounded-lg bg-slate-50 border border-slate-200 space-y-2.5 text-xs">
                <div>
                  <p className="text-slate-400 uppercase font-semibold text-[10px]">
                    Document Title
                  </p>
                  <p className="text-slate-900 font-medium mt-0.5">
                    {activeCitation.title}
                  </p>
                </div>
                <div>
                  <p className="text-slate-400 uppercase font-semibold text-[10px]">
                    Document ID
                  </p>
                  <p className="font-mono text-slate-700 break-all mt-0.5">
                    {activeCitation.document_id}
                  </p>
                </div>
                {activeCitation.page !== undefined &&
                  activeCitation.page !== null && (
                    <div>
                      <p className="text-slate-400 uppercase font-semibold text-[10px]">
                        Page
                      </p>
                      <p className="text-slate-800 mt-0.5">
                        Page {activeCitation.page}
                      </p>
                    </div>
                  )}
                {activeCitation.chunk_id && (
                  <div>
                    <p className="text-slate-400 uppercase font-semibold text-[10px]">
                      Chunk ID
                    </p>
                    <p className="font-mono text-slate-700 break-all mt-0.5">
                      {activeCitation.chunk_id}
                    </p>
                  </div>
                )}
              </div>
            </div>

            <Link
              href="/dashboard/documents"
              className="mt-4 w-full py-2 px-3 rounded-lg bg-slate-900 hover:bg-slate-800 text-white text-xs font-semibold text-center transition"
            >
              View in Document Library
            </Link>
          </aside>
        )}
      </div>
    </DashboardShell>
  );
}
