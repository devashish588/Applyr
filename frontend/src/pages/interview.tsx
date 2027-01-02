import { useState, useEffect } from "react"
import { useSearchParams, Link } from "react-router-dom"
import {
  GraduationCap, Sparkles, CheckCircle2, HelpCircle, Send, Award,
  AlertCircle, RefreshCw, BookOpen, ChevronRight, MessageSquare
} from "lucide-react"
import { Topbar } from "@/components/layout/topbar"
import { Button } from "@/components/ui/button"
import { Card, CardHeader, CardTitle, CardContent } from "@/components/ui/card"
import { FormattedText } from "@/components/ui/formatted-text"
import { fetchInterviewPrep as fetchGenericPrep, evaluateInterviewAnswer } from "@/api/interview"
import { fetchInterviewPrep as fetchAppPrep } from "@/api/interviews"
import type { InterviewPrepKit, InterviewEvaluation } from "@/types/api"
import { cn, errorReason } from "@/lib/utils"

export default function InterviewPage({ embedded = false }: { embedded?: boolean }) {
  const [searchParams] = useSearchParams()
  const appId = searchParams.get("appId")
  const [jobTitle, setJobTitle] = useState("")
  const [company, setCompany] = useState("")
  const [jdText, setJdText] = useState("")
  const [loadingPrep, setLoadingPrep] = useState(false)
  const [prepKit, setPrepKit] = useState<InterviewPrepKit | null>(null)

  // Interactive Answer Practice
  const [selectedQuestion, setSelectedQuestion] = useState("")
  const [userAnswer, setUserAnswer] = useState("")
  const [problem, setProblem] = useState<string | null>(null)
  const [evaluating, setEvaluating] = useState(false)
  const [evaluation, setEvaluation] = useState<InterviewEvaluation | null>(null)

  useEffect(() => {
    if (appId) {
      setLoadingPrep(true)
      fetchAppPrep(Number(appId)).then(p => {
        const kit = (p as any)?.kit || p
        if (kit) setPrepKit(kit as any)
        const qs = (kit as any)?.likely_questions?.[0] || (kit as any)?.behavioral_questions?.[0]?.question
        if (qs) setSelectedQuestion(qs)
      }).catch((e) => setProblem(`Your questions didn't load. ${errorReason(e)}`)).finally(() => setLoadingPrep(false))
    }
  }, [appId])

  const handleGeneratePrep = async () => {
    setProblem(null)
    if (!appId && !jobTitle.trim()) return setProblem("Say which role it's for first.")
    setLoadingPrep(true)
    setEvaluation(null)
    try {
      if (appId) {
        const p = await fetchAppPrep(Number(appId))
        const kit = (p as any)?.kit || p
        if (kit) {
          setPrepKit(kit as any)
          const q = (kit as any)?.likely_questions?.[0] || (kit as any)?.behavioral_questions?.[0]?.question
          if (q) setSelectedQuestion(q)
        }
        return
      }
      const res = await fetchGenericPrep({
        title: jobTitle,
        company: company,
        jd_text: jdText,
      })
      if (res.success && res.prep) {
        setPrepKit(res.prep)
        if (res.prep.behavioral_questions.length > 0) {
          setSelectedQuestion(res.prep.behavioral_questions[0].question)
        }
      }
    } catch (err) {
      setProblem(`No questions were made. ${errorReason(err)}`)
    } finally {
      setLoadingPrep(false)
    }
  }

  const handleEvaluateAnswer = async () => {
    if (!selectedQuestion || !userAnswer.trim() || evaluating) return
    setEvaluating(true)
    setProblem(null)
    try {
      const res = await evaluateInterviewAnswer({
        question: selectedQuestion,
        user_answer: userAnswer,
      })
      if (res.success && res.evaluation) {
        setEvaluation(res.evaluation)
      }
    } catch (err) {
      setProblem(`Your answer wasn't read. ${errorReason(err)}`)
    } finally {
      setEvaluating(false)
    }
  }

  return (
    <>
      {!embedded && <Topbar parent={{ to: "/opportunities", label: "Applications" }} title="Interview prep" icon={<GraduationCap className="h-4 w-4 text-text-muted" />} />}
      <div className="w-full min-w-0 flex-1 overflow-y-auto p-4 sm:p-6 max-w-6xl mx-auto space-y-6">

        {appId && (
          <div className="rounded-xl border border-accent/30 bg-accent/[0.03] p-4 text-xs flex items-center justify-between">
            <div className="flex items-center gap-2">
              <Sparkles className="h-4 w-4 text-accent" />
              <span>These questions are for <Link to={`/applications/${appId}`} className="font-semibold text-accent-sub hover:underline">this application</Link></span>
            </div>
          </div>
        )}

        {/* Generator Inputs Header */}
        <Card className="rounded-xl border-border bg-bg-secondary">
          <CardHeader className="py-4">
            <CardTitle className="text-xs font-medium uppercase tracking-wider text-text-muted flex items-center gap-2">
              <BookOpen className="h-3.5 w-3.5 text-accent" /> What is the interview for?
            </CardTitle>
          </CardHeader>
          <CardContent className="space-y-4 text-xs">
            <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
              <div>
                <label htmlFor="iv-role" className="text-[11px] font-medium text-text-secondary mb-1 block">Role</label>
                <input id="iv-role"
                  type="text"
                  value={jobTitle}
                  onChange={(e) => setJobTitle(e.target.value)}
                  placeholder="e.g. Senior Backend Engineer"
                  className="h-9 w-full rounded-lg border border-border bg-white/[0.02] px-3 text-xs text-text-primary outline-none transition focus:border-accent/60 focus:ring-1 focus:ring-accent/15 placeholder:text-text-faint"
                />
              </div>
              <div>
                <label htmlFor="iv-company" className="text-[11px] font-medium text-text-secondary mb-1 block">Company</label>
                <input id="iv-company"
                  type="text"
                  value={company}
                  onChange={(e) => setCompany(e.target.value)}
                  placeholder="e.g. Stripe, Google, Acme Corp"
                  className="h-9 w-full rounded-lg border border-border bg-white/[0.02] px-3 text-xs text-text-primary outline-none transition focus:border-accent/60 focus:ring-1 focus:ring-accent/15 placeholder:text-text-faint"
                />
              </div>
            </div>
            <div>
              <label htmlFor="iv-post" className="text-[11px] font-medium text-text-secondary mb-1 block">Text of the job post (optional)</label>
              <textarea id="iv-post"
                rows={2}
                value={jdText}
                onChange={(e) => setJdText(e.target.value)}
                placeholder="Paste it for questions about this job"
                className="w-full rounded-lg border border-border bg-white/[0.02] p-3 text-xs text-text-primary outline-none transition focus:border-accent/60 focus:ring-1 focus:ring-accent/15 placeholder:text-text-faint"
              />
            </div>
            <div className="flex justify-end">
              <Button onClick={handleGeneratePrep} disabled={loadingPrep} className="h-8 text-xs font-medium gap-2">
                {loadingPrep ? <RefreshCw className="h-3.5 w-3.5 animate-spin" /> : <Sparkles className="h-3.5 w-3.5" />}
                <span>{loadingPrep ? "Writing questions…" : "Get questions"}</span>
              </Button>
            </div>
          </CardContent>
        </Card>

        {problem && <p role="alert" className="rounded-lg border border-coral/30 bg-coral/[0.06] px-3 py-2 text-[13px] text-coral">{problem}</p>}

        {/* Generated Kit Display */}
        {prepKit?.offline && (
          <div className="text-xs text-amber bg-amber/10 border border-amber/30 rounded-lg p-3">
            AI is unavailable right now (check your AI keys in Settings), so these are general questions, not ones
            about this job or company.
          </div>
        )}
        {prepKit ? (
          <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">

            {/* Questions & Insights Column */}
            <div className="space-y-6">

              {/* Behavioral Questions */}
              <Card className="rounded-xl border-border">
                <CardHeader className="py-4">
                  <CardTitle className="text-xs font-medium uppercase tracking-wider text-text-muted flex items-center gap-2">
                    <HelpCircle className="h-3.5 w-3.5 text-accent" /> Questions about you
                  </CardTitle>
                </CardHeader>
                <CardContent className="space-y-3">
                  {prepKit.behavioral_questions.map((bq, idx) => {
                    const isSelected = selectedQuestion === bq.question
                    return (
                      <div
                        key={idx}
                        role="button" tabIndex={0} aria-pressed={isSelected}
                        onClick={() => setSelectedQuestion(bq.question)}
                        onKeyDown={(e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); setSelectedQuestion(bq.question) } }}
                        className={cn(
                          "p-3.5 rounded-lg border cursor-pointer transition text-xs space-y-2",
                          isSelected
                            ? "border-accent/60 bg-accent/[0.04]"
                            : "border-border/60 bg-white/[0.01] hover:border-border hover:bg-white/[0.02]"
                        )}
                      >
                        <div className="flex items-center justify-between">
                          <span className="text-[10px] font-semibold text-accent tracking-wide uppercase">{bq.category}</span>
                          {isSelected && (
                            <span className="text-[10px] text-accent font-medium bg-accent/10 px-2 py-0.5 rounded-full">
                              Active Practice
                            </span>
                          )}
                        </div>
                        <p className="font-medium text-text-primary leading-snug">{bq.question}</p>
                        <p className="text-[11px] text-text-muted pt-2 border-t border-border/40 leading-relaxed">
                          <strong className="text-text-secondary font-medium">How to answer: </strong>
                          {bq.star_guidance}
                        </p>
                      </div>
                    )
                  })}
                </CardContent>
              </Card>

              {/* Technical Questions */}
              <Card className="rounded-xl border-border">
                <CardHeader className="py-4">
                  <CardTitle className="text-xs font-medium uppercase tracking-wider text-text-muted flex items-center gap-2">
                    <Sparkles className="h-3.5 w-3.5 text-accent" /> Technical questions
                  </CardTitle>
                </CardHeader>
                <CardContent className="space-y-3">
                  {prepKit.technical_questions.map((tq, idx) => {
                    const isSelected = selectedQuestion === tq.question
                    return (
                      <div
                        key={idx}
                        role="button" tabIndex={0} aria-pressed={isSelected}
                        onClick={() => setSelectedQuestion(tq.question)}
                        onKeyDown={(e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); setSelectedQuestion(tq.question) } }}
                        className={cn(
                          "p-3.5 rounded-lg border cursor-pointer transition text-xs space-y-2",
                          isSelected
                            ? "border-accent/60 bg-accent/[0.04]"
                            : "border-border/60 bg-white/[0.01] hover:border-border hover:bg-white/[0.02]"
                        )}
                      >
                        <div className="flex items-center justify-between">
                          <span className="text-[10px] font-semibold text-accent tracking-wide uppercase">{tq.topic}</span>
                        </div>
                        <p className="font-medium text-text-primary leading-snug">{tq.question}</p>
                        <p className="text-[11px] text-text-muted pt-2 border-t border-border/40 leading-relaxed">
                          <strong className="text-text-secondary font-medium">A good answer covers: </strong>
                          {tq.expected_answer_outline}
                        </p>
                      </div>
                    )
                  })}
                </CardContent>
              </Card>

              {/* Company Insights & Talking Points */}
              <Card className="rounded-xl border-border">
                <CardHeader className="py-4">
                  <CardTitle className="text-xs font-medium uppercase tracking-wider text-text-muted flex items-center gap-2">
                    <CheckCircle2 className="h-3.5 w-3.5 text-emerald-400" /> From the job post, and what to bring up
                  </CardTitle>
                </CardHeader>
                <CardContent className="space-y-3 text-xs">
                  <div className="text-text-secondary leading-relaxed bg-white/[0.02] p-3 rounded-lg border border-border/60 text-[11px]">
                    <FormattedText content={prepKit.company_insights} />
                  </div>
                  <p className="text-[11px] text-text-faint">
                    Not researched: the AI has no web access, so only points quoted from the job post are shown.
                    {(prepKit.company_insights_dropped ?? 0) > 0 &&
                      ` ${prepKit.company_insights_dropped} AI note${prepKit.company_insights_dropped === 1 ? "" : "s"} with no quote in the post ${prepKit.company_insights_dropped === 1 ? "was" : "were"} left out.`}
                  </p>
                  <div className="space-y-1.5 pt-1">
                    {prepKit.talking_points.length > 0 && <span className="text-[11px] font-medium text-text-muted">Bring up:</span>}
                    {prepKit.talking_points.map((tp, idx) => (
                      <div key={idx} className="flex items-start gap-2 text-[11px] text-text-secondary">
                        <span className="h-1.5 w-1.5 rounded-full bg-accent mt-1.5 shrink-0" />
                        <span>{tp}</span>
                      </div>
                    ))}
                  </div>
                </CardContent>
              </Card>

            </div>

            {/* Practice Simulator Column */}
            <div className="space-y-6">
              <Card className="rounded-xl border-border">
                <CardHeader className="py-4">
                  <CardTitle className="text-xs font-medium uppercase tracking-wider text-text-muted flex items-center gap-2">
                    <Award className="h-3.5 w-3.5 text-amber" /> Practise an answer
                  </CardTitle>
                </CardHeader>
                <CardContent className="space-y-4 text-xs">
                  <div>
                    <p className="text-[11px] font-medium text-text-muted mb-1">Question</p>
                    <div className="p-3 rounded-lg bg-bg-secondary border border-border text-xs font-medium text-text-primary leading-snug">
                      {selectedQuestion || "Pick a question to practise."}
                    </div>
                  </div>

                  <div>
                    <label htmlFor="iv-answer" className="text-[11px] font-medium text-text-muted mb-1 block">Your answer</label>
                    <textarea id="iv-answer"
                      rows={6}
                      value={userAnswer}
                      onChange={(e) => setUserAnswer(e.target.value)}
                      placeholder="What was the situation, what did you do, and what came of it?"
                      className="w-full rounded-lg border border-border bg-white/[0.02] p-3 text-xs text-text-primary outline-none transition focus:border-accent/60 focus:ring-1 focus:ring-accent/15 placeholder:text-text-faint"
                    />
                  </div>

                  <Button
                    onClick={handleEvaluateAnswer}
                    disabled={evaluating || !selectedQuestion || !userAnswer.trim()}
                    className="w-full h-9 text-xs font-medium gap-2"
                  >
                    {evaluating ? <RefreshCw className="h-3.5 w-3.5 animate-spin" /> : <Send className="h-3.5 w-3.5" />}
                    <span>Ask AI about my answer</span>
                  </Button>

                  {/* Feedback Display */}
                  {evaluation && (
                    <div className="space-y-3 pt-3 border-t border-border/60">
                      <div className="flex items-center justify-between bg-white/[0.02] p-3 rounded-lg border border-border/60">
                        <span className="text-xs font-medium text-text-muted">Score</span>
                        <span className={cn(
                          "text-base font-bold",
                          evaluation.score == null ? "text-text-muted" : evaluation.score >= 75 ? "text-emerald-400" : evaluation.score >= 50 ? "text-amber" : "text-coral"
                        )}>
                          {evaluation.score == null ? "Not scored" : `${evaluation.score} / 100`}
                        </span>
                      </div>

                      <div className="text-xs leading-relaxed text-text-secondary bg-bg-secondary p-3 rounded-lg border border-border/60">
                        <span className="font-medium text-accent block mb-1">{evaluation.offline ? "AI feedback unavailable:" : "What AI thinks:"}</span>
                        <FormattedText content={evaluation.feedback} />
                      </div>

                      {evaluation.strengths && evaluation.strengths.length > 0 && (
                        <div className="space-y-1">
                          <span className="text-[11px] font-medium text-emerald-400 flex items-center gap-1">
                            <CheckCircle2 className="h-3 w-3" /> Key Strengths
                          </span>
                          <ul className="list-disc list-inside text-[11px] text-text-muted space-y-0.5 pl-1">
                            {evaluation.strengths.map((s, i) => (
                              <li key={i}>{s}</li>
                            ))}
                          </ul>
                        </div>
                      )}

                      {evaluation.areas_for_improvement && evaluation.areas_for_improvement.length > 0 && (
                        <div className="space-y-1">
                          <span className="text-[11px] font-medium text-amber flex items-center gap-1">
                            <AlertCircle className="h-3 w-3" /> Areas for Refinement
                          </span>
                          <ul className="list-disc list-inside text-[11px] text-text-muted space-y-0.5 pl-1">
                            {evaluation.areas_for_improvement.map((a, i) => (
                              <li key={i}>{a}</li>
                            ))}
                          </ul>
                        </div>
                      )}

                      {evaluation.sample_improved_answer && (
                        <div className="p-3 rounded-lg bg-accent/[0.04] border border-accent/20 text-xs text-text-primary space-y-1">
                          <span className="font-medium text-accent block">Model High-Scoring Answer:</span>
                          <FormattedText content={evaluation.sample_improved_answer} />
                        </div>
                      )}
                    </div>
                  )}
                </CardContent>
              </Card>
            </div>

          </div>
        ) : (
          <div className="text-center py-12 border border-dashed border-border/60 rounded-xl">
            <GraduationCap className="h-8 w-8 text-text-faint mx-auto mb-2" />
            <h3 className="text-sm font-medium text-text-secondary">No Interview Kit Loaded</h3>
            <p className="text-xs text-text-faint max-w-sm mx-auto mt-1">Configure target role details above and click "Generate Interview Kit" to start practicing.</p>
          </div>
        )}

      </div>
    </>
  )
}
