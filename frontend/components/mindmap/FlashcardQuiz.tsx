'use client';

import { useEffect, useMemo, useState } from 'react';
import {
  CheckCircle2, ChevronLeft, ChevronRight, HelpCircle,
  Layers, ListChecks, RotateCcw, XCircle,
} from 'lucide-react';
import { Flashcard, MindmapNode } from '@/lib/types';

interface FlashcardQuizProps {
  cards: Flashcard[];
  nodes?: MindmapNode[];
}

const OPTION_LETTERS = ['A', 'B', 'C', 'D'] as const;

function stripSlidePrefix(text: string): string {
  return (text || '').replace(/\[?\bSlide\s*\d+\]?\s*[:\-–.]?\s*/gi, '').replace(/\s+/g, ' ').trim();
}

function hashString(str: string): number {
  let h = 2166136261;
  for (let i = 0; i < str.length; i++) {
    h ^= str.charCodeAt(i);
    h = Math.imul(h, 16777619);
  }
  return Math.abs(h);
}

export function FlashcardQuiz({ cards, nodes = [] }: FlashcardQuizProps) {
  const [currentIndex, setCurrentIndex] = useState(0);
  const [flipped, setFlipped] = useState(false);
  const [quizMode, setQuizMode] = useState<'mcq' | 'flip'>('mcq');
  const [selectedAnswers, setSelectedAnswers] = useState<Record<number, number>>({});
  const [shuffleSeed, setShuffleSeed] = useState(0);

  const nodeLabels = useMemo(
    () => new Map(nodes.map((node) => [node.id, stripSlidePrefix(node.label)])),
    [nodes]
  );

  const cleanedCards = useMemo(
    () =>
      cards.map((c) => ({
        ...c,
        front: stripSlidePrefix(c.front),
        back: stripSlidePrefix(c.back),
      })),
    [cards]
  );

  useEffect(() => {
    setCurrentIndex(0);
    setFlipped(false);
    setSelectedAnswers({});
  }, [cards]);

  // Xây dựng bộ 4 đáp án A, B, C, D cho từng câu hỏi
  const mcqQuestions = useMemo(() => {
    const allCardBacks = cleanedCards
      .map((c) => c.back)
      .filter((b) => b && b.length >= 4);

    const allNodeDescs = nodes
      .map((n) => stripSlidePrefix(n.description || ''))
      .filter((d) => d && d.length >= 15);

    const fallbackDistractors = [
      'Nội dung này không được đề cập trực tiếp trong tài liệu nguồn.',
      'Đây là thông tin phụ trợ nằm ngoài luận điểm chính của bài học.',
      'Khái niệm này thuộc một nhánh chủ đề khác trong tài liệu.',
    ];

    return cleanedCards.map((card, idx) => {
      const correct = card.back;
      const correctNorm = correct.toLowerCase();

      const candidatePool: string[] = [];
      const seen = new Set<string>([correctNorm]);

      // Ưu tiên lấy đáp án của các thẻ flashcard khác làm phương án nhiễu
      for (let offset = 1; offset < allCardBacks.length; offset++) {
        const candidate = allCardBacks[(idx + offset) % allCardBacks.length];
        const norm = candidate.toLowerCase();
        if (!seen.has(norm)) {
          seen.add(norm);
          candidatePool.push(candidate);
        }
        if (candidatePool.length >= 6) break;
      }

      // Bổ sung từ mô tả của các nhánh mindmap khác nếu tài liệu có ít hơn 4 thẻ
      if (candidatePool.length < 3) {
        for (const desc of allNodeDescs) {
          const norm = desc.toLowerCase();
          if (!seen.has(norm)) {
            seen.add(norm);
            candidatePool.push(desc);
          }
          if (candidatePool.length >= 4) break;
        }
      }

      // Dự phòng nếu vẫn chưa đủ 3 phương án nhiễu
      for (const fb of fallbackDistractors) {
        if (candidatePool.length >= 3) break;
        const norm = fb.toLowerCase();
        if (!seen.has(norm)) {
          seen.add(norm);
          candidatePool.push(fb);
        }
      }

      // Chọn 3 phương án nhiễu và trộn vị trí A, B, C, D một cách nhất quán
      const seed = hashString(`${idx}-${card.front}-${shuffleSeed}`);
      const distractors = candidatePool.slice(0, 3);
      const rawOptions = [
        { text: correct, isCorrect: true },
        ...distractors.map((d) => ({ text: d, isCorrect: false })),
      ];

      // Hoán vị dựa trên seed để đáp án đúng rải đều ở các vị trí A, B, C, D
      const options = [...rawOptions];
      for (let i = options.length - 1; i > 0; i--) {
        const j = (seed + i * 31) % (i + 1);
        const temp = options[i];
        options[i] = options[j];
        options[j] = temp;
      }

      const correctIndex = options.findIndex((o) => o.isCorrect);
      return {
        options,
        correctIndex,
      };
    });
  }, [cleanedCards, nodes, shuffleSeed]);

  if (!cleanedCards.length) {
    return <p className="py-10 text-center text-sm text-slate-500">Không có flashcard nào.</p>;
  }

  const card = cleanedCards[currentIndex];
  const currentMcq = mcqQuestions[currentIndex];
  const selectedOption = selectedAnswers[currentIndex];
  const hasAnswered = selectedOption !== undefined;
  const isCorrect = hasAnswered && selectedOption === currentMcq.correctIndex;

  const topic = card.node_id ? nodeLabels.get(card.node_id) : undefined;
  const progress = ((currentIndex + 1) / cleanedCards.length) * 100;

  const answeredCount = Object.keys(selectedAnswers).length;
  const correctCount = Object.entries(selectedAnswers).filter(
    ([qIdx, optIdx]) => mcqQuestions[Number(qIdx)]?.correctIndex === optIdx
  ).length;

  const moveTo = (index: number) => {
    setCurrentIndex(index);
    setFlipped(false);
  };
  const moveNext = () => moveTo(currentIndex === cleanedCards.length - 1 ? 0 : currentIndex + 1);

  const handleSelectOption = (optionIdx: number) => {
    setSelectedAnswers((prev) => ({
      ...prev,
      [currentIndex]: optionIdx,
    }));
  };

  const handleResetQuiz = () => {
    setSelectedAnswers({});
    setShuffleSeed((s) => s + 1);
    setCurrentIndex(0);
    setFlipped(false);
  };

  return (
    <div className="mx-auto w-full max-w-3xl py-2">
      {/* Thanh chuyển chế độ Trắc nghiệm A,B,C,D / Lật thẻ & Thống kê điểm */}
      <div className="mb-4 flex flex-wrap items-center justify-between gap-3 rounded-xl border border-white/10 bg-surface-800/60 px-3.5 py-2.5">
        <div className="flex items-center gap-1.5">
          <button
            type="button"
            onClick={() => setQuizMode('mcq')}
            className={`inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-xs font-medium transition-all cursor-pointer ${
              quizMode === 'mcq'
                ? 'bg-brand-500 text-white shadow-sm'
                : 'text-slate-400 hover:bg-white/5 hover:text-slate-200'
            }`}
          >
            <ListChecks size={14} />
            Trắc nghiệm A, B, C, D
          </button>
          <button
            type="button"
            onClick={() => setQuizMode('flip')}
            className={`inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-xs font-medium transition-all cursor-pointer ${
              quizMode === 'flip'
                ? 'bg-brand-500 text-white shadow-sm'
                : 'text-slate-400 hover:bg-white/5 hover:text-slate-200'
            }`}
          >
            <Layers size={14} />
            Lật thẻ
          </button>
        </div>

        <div className="flex items-center gap-3 text-xs">
          {quizMode === 'mcq' && (
            <span className="rounded-lg border border-emerald-500/25 bg-emerald-500/10 px-2.5 py-1 font-medium text-emerald-300">
              Đúng: {correctCount} / {answeredCount} ({cleanedCards.length} câu)
            </span>
          )}
          {answeredCount > 0 && (
            <button
              type="button"
              onClick={handleResetQuiz}
              className="inline-flex items-center gap-1 rounded-lg border border-white/10 px-2.5 py-1 text-slate-300 hover:bg-white/5 cursor-pointer"
              title="Làm lại bài trắc nghiệm và đảo thứ tự đáp án"
            >
              <RotateCcw size={12} /> Làm lại
            </button>
          )}
        </div>
      </div>

      {/* Thông tin câu hiện tại */}
      <div className="mb-3 flex flex-wrap items-center justify-between gap-2 text-xs text-slate-500">
        <span className="font-medium text-slate-300">
          Câu {currentIndex + 1} / {cleanedCards.length}
        </span>
        <div className="flex flex-wrap items-center justify-end gap-x-3 gap-y-1">
          {topic && (
            <span className="max-w-[360px] truncate">
              Nhánh: <span className="text-brand-300 font-medium">{topic}</span>
            </span>
          )}
          {quizMode === 'flip' && <span>{flipped ? 'Mặt đáp án' : 'Mặt câu hỏi'}</span>}
        </div>
      </div>

      {/* Thanh tiến độ */}
      <div className="mb-5 h-1.5 overflow-hidden rounded-full bg-white/5">
        <div
          className="h-full rounded-full bg-gradient-to-r from-brand-500 to-purple-500 transition-all duration-300"
          style={{ width: `${progress}%` }}
        />
      </div>

      {quizMode === 'mcq' ? (
        <div className="space-y-4">
          {/* Khung câu hỏi */}
          <div className="rounded-2xl border border-brand-400/30 bg-gradient-to-br from-[#20254b] via-surface-800 to-[#282044] p-6 shadow-xl">
            <div className="mb-3 flex items-center justify-between">
              <span className="inline-flex items-center gap-1.5 rounded-full border border-brand-300/20 bg-brand-400/10 px-3 py-1 text-[10px] font-semibold uppercase tracking-[0.18em] text-brand-200">
                <HelpCircle size={12} /> Câu hỏi trắc nghiệm
              </span>
              {hasAnswered && (
                <span
                  className={`inline-flex items-center gap-1 rounded-full px-2.5 py-0.5 text-xs font-semibold ${
                    isCorrect
                      ? 'bg-emerald-500/20 text-emerald-300 border border-emerald-500/30'
                      : 'bg-rose-500/20 text-rose-300 border border-rose-500/30'
                  }`}
                >
                  {isCorrect ? (
                    <>
                      <CheckCircle2 size={13} /> Chính xác!
                    </>
                  ) : (
                    <>
                      <XCircle size={13} /> Chưa chính xác
                    </>
                  )}
                </span>
              )}
            </div>
            <p className="whitespace-pre-wrap text-lg font-medium leading-relaxed text-slate-100 sm:text-xl">
              {card.front}
            </p>
          </div>

          {/* 4 phương án A, B, C, D */}
          <div className="grid gap-2.5">
            {currentMcq.options.map((opt, optIdx) => {
              const letter = OPTION_LETTERS[optIdx] ?? String.fromCharCode(65 + optIdx);
              const isSelected = selectedOption === optIdx;
              const isRightOption = optIdx === currentMcq.correctIndex;

              let cardStyle =
                'border-white/10 bg-surface-800/70 hover:border-brand-400/50 hover:bg-surface-800 text-slate-200';
              let badgeStyle =
                'bg-white/10 text-slate-300 border-white/15';

              if (hasAnswered) {
                if (isRightOption) {
                  cardStyle =
                    'border-emerald-500/60 bg-emerald-500/15 text-emerald-100 shadow-md shadow-emerald-950/30';
                  badgeStyle =
                    'bg-emerald-500 text-white border-emerald-400';
                } else if (isSelected && !isRightOption) {
                  cardStyle =
                    'border-rose-500/60 bg-rose-500/15 text-rose-100';
                  badgeStyle =
                    'bg-rose-500 text-white border-rose-400';
                } else {
                  cardStyle =
                    'border-white/5 bg-surface-800/35 text-slate-400 opacity-70';
                  badgeStyle =
                    'bg-white/5 text-slate-500 border-white/5';
                }
              }

              return (
                <button
                  key={optIdx}
                  type="button"
                  onClick={() => handleSelectOption(optIdx)}
                  className={`flex w-full items-start gap-3.5 rounded-xl border p-4 text-left transition-all cursor-pointer ${cardStyle}`}
                >
                  <span
                    className={`flex h-7 w-7 shrink-0 items-center justify-center rounded-lg border text-xs font-bold transition-colors ${badgeStyle}`}
                  >
                    {letter}
                  </span>
                  <span className="flex-1 text-sm leading-relaxed pt-0.5">
                    {opt.text}
                  </span>
                  {hasAnswered && isRightOption && (
                    <CheckCircle2 size={18} className="shrink-0 text-emerald-400 mt-0.5" />
                  )}
                  {hasAnswered && isSelected && !isRightOption && (
                    <XCircle size={18} className="shrink-0 text-rose-400 mt-0.5" />
                  )}
                </button>
              );
            })}
          </div>
        </div>
      ) : (
        <div className="[perspective:1200px]">
          <button
            type="button"
            onClick={() => setFlipped((value) => !value)}
            aria-pressed={flipped}
            aria-label={flipped ? 'Lật về câu hỏi' : 'Lật thẻ để xem đáp án'}
            className="group relative block min-h-[300px] w-full rounded-3xl text-center outline-none focus-visible:ring-2 focus-visible:ring-brand-400"
          >
            <span
              className="absolute inset-0 flex min-h-[300px] flex-col items-center justify-center rounded-3xl border border-brand-400/30 bg-gradient-to-br from-[#20254b] via-surface-800 to-[#282044] p-7 shadow-xl transition-transform duration-500 [transform-style:preserve-3d] group-hover:border-brand-300/50 sm:p-10"
              style={{ transform: flipped ? 'rotateY(180deg)' : 'rotateY(0deg)', backfaceVisibility: 'hidden' }}
            >
              <span className="mb-5 rounded-full border border-brand-300/20 bg-brand-400/10 px-3 py-1 text-[10px] font-semibold uppercase tracking-[0.2em] text-brand-200">
                Câu hỏi
              </span>
              <span className="whitespace-pre-wrap text-xl font-medium leading-relaxed text-slate-100 sm:text-2xl">
                {card.front}
              </span>
              <span className="mt-8 inline-flex items-center gap-2 text-xs text-slate-400">
                <RotateCcw size={13} /> Chạm hoặc nhấn để lật thẻ
              </span>
            </span>
            <span
              className="absolute inset-0 flex min-h-[300px] flex-col items-center justify-center rounded-3xl border border-emerald-400/30 bg-gradient-to-br from-[#12382f] via-surface-800 to-[#173044] p-7 shadow-xl transition-transform duration-500 [transform-style:preserve-3d] group-hover:border-emerald-300/50 sm:p-10"
              style={{ transform: flipped ? 'rotateY(0deg)' : 'rotateY(-180deg)', backfaceVisibility: 'hidden' }}
            >
              <span className="mb-5 rounded-full border border-emerald-300/20 bg-emerald-400/10 px-3 py-1 text-[10px] font-semibold uppercase tracking-[0.2em] text-emerald-200">
                Đáp án và giải thích
              </span>
              <span className="whitespace-pre-wrap text-lg leading-relaxed text-emerald-50 sm:text-xl">
                {card.back}
              </span>
              <span className="mt-8 inline-flex items-center gap-2 text-xs text-emerald-100/60">
                <RotateCcw size={13} /> Chạm để xem lại câu hỏi
              </span>
            </span>
          </button>
        </div>
      )}

      {/* Thanh điều hướng câu hỏi */}
      <div className="mt-5 flex items-center justify-between gap-3">
        <button
          type="button"
          onClick={() => moveTo(Math.max(0, currentIndex - 1))}
          disabled={currentIndex === 0}
          className="inline-flex items-center gap-1 rounded-xl border border-white/10 px-4 py-2.5 text-sm text-slate-300 transition-colors hover:bg-white/5 disabled:cursor-not-allowed disabled:opacity-35 cursor-pointer"
        >
          <ChevronLeft size={17} /> Câu trước
        </button>

        {quizMode === 'flip' ? (
          <button
            type="button"
            onClick={() => setFlipped((value) => !value)}
            className="rounded-xl bg-brand-500/15 px-4 py-2.5 text-sm font-medium text-brand-200 transition-colors hover:bg-brand-500/25 cursor-pointer"
          >
            {flipped ? 'Ẩn đáp án' : 'Hiện đáp án'}
          </button>
        ) : (
          <div className="flex flex-wrap items-center justify-center gap-1.5">
            {cleanedCards.map((_, idx) => {
              const ans = selectedAnswers[idx];
              const isDone = ans !== undefined;
              const isRight = isDone && ans === mcqQuestions[idx]?.correctIndex;
              return (
                <button
                  key={idx}
                  type="button"
                  onClick={() => moveTo(idx)}
                  className={`h-7 w-7 rounded-lg text-xs font-semibold transition-all cursor-pointer ${
                    idx === currentIndex
                      ? 'ring-2 ring-brand-400 bg-brand-500 text-white'
                      : isRight
                        ? 'bg-emerald-500/20 text-emerald-300 border border-emerald-500/30'
                        : isDone
                          ? 'bg-rose-500/20 text-rose-300 border border-rose-500/30'
                          : 'bg-white/5 text-slate-400 hover:bg-white/10'
                  }`}
                  title={`Câu ${idx + 1}`}
                >
                  {idx + 1}
                </button>
              );
            })}
          </div>
        )}

        <button
          type="button"
          onClick={moveNext}
          className="inline-flex items-center gap-1 rounded-xl border border-white/10 px-4 py-2.5 text-sm text-slate-300 transition-colors hover:bg-white/5 cursor-pointer"
        >
          {currentIndex === cleanedCards.length - 1 ? 'Làm từ đầu' : 'Câu tiếp'} <ChevronRight size={17} />
        </button>
      </div>
    </div>
  );
}
