/**
 * Lexilume — Reusable Multi-Layer Validation Feedback & Re-validation Panel
 *
 * Displays structured validation outcomes (errors, warnings, info, layer checks,
 * suggested fixes, quality score, and optional AI evaluator scores) inside the
 * Admin moderation queue, and allows editing & re-validating drafts inline.
 */

import React, { useState } from 'react';
import {
  AlertTriangle,
  CheckCircle2,
  ChevronDown,
  ChevronUp,
  Edit3,
  Info,
  RefreshCw,
  ShieldAlert,
  Sparkles,
} from 'lucide-react';
import { PendingContentItem, ValidationIssue, ValidationReport } from '../../types';
import { Button } from '../../components/common/Button';
import { Badge } from '../../components/common/Badge';

interface ValidationFeedbackPanelProps {
  item: PendingContentItem;
  tone?: 'light' | 'dark';
  onRevalidate?: (
    id: string,
    updates?: { content?: Record<string, unknown>; title?: string }
  ) => Promise<void>;
}

function buildFallbackIssues(report: ValidationReport): ValidationIssue[] {
  const result: ValidationIssue[] = [];
  for (const err of report.errors || []) {
    result.push({
      location: 'content',
      severity: 'error',
      rule: 'validation.error',
      message: err,
      layer: 'structural',
    });
  }
  for (const warn of report.warnings || []) {
    result.push({
      location: 'content',
      severity: 'warning',
      rule: 'validation.warning',
      message: warn,
      layer: 'pedagogy',
    });
  }
  for (const note of report.info || []) {
    result.push({
      location: 'content',
      severity: 'info',
      rule: 'validation.info',
      message: note,
      layer: 'pedagogy',
    });
  }
  return result;
}

export const ValidationFeedbackPanel: React.FC<ValidationFeedbackPanelProps> = ({
  item,
  tone = 'light',
  onRevalidate,
}) => {
  const report = item.validationReport ?? null;
  const hasFailures =
    item.validationPassed === false || (report ? report.passed === false : false);
  const issues: ValidationIssue[] = report
    ? report.issues && report.issues.length > 0
      ? report.issues
      : buildFallbackIssues(report)
    : [];
  const errorIssues = issues.filter(i => i.severity === 'error');
  const warningIssues = issues.filter(i => i.severity === 'warning');
  const infoIssues = issues.filter(i => i.severity === 'info');

  const [expanded, setExpanded] = useState<boolean>(hasFailures || warningIssues.length > 0);
  const [editing, setEditing] = useState(false);
  const [editTitle, setEditTitle] = useState(item.titleOrTerm);
  const [editJson, setEditJson] = useState(() => {
    const rawContent = item.draftPayload?.content;
    return rawContent ? JSON.stringify(rawContent, null, 2) : '';
  });
  const [jsonError, setJsonError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);

  const isDark = tone === 'dark';

  const handleOpenEdit = () => {
    setEditTitle(item.titleOrTerm);
    const rawContent = item.draftPayload?.content;
    setEditJson(rawContent ? JSON.stringify(rawContent, null, 2) : '');
    setJsonError(null);
    setEditing(prev => !prev);
  };

  const handleRunRevalidate = async (withEdits: boolean) => {
    if (!onRevalidate) return;
    setJsonError(null);
    let parsedContent: Record<string, unknown> | undefined;
    if (withEdits && editJson.trim()) {
      try {
        const parsed = JSON.parse(editJson);
        if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
          setJsonError('Draft content must be a JSON object.');
          return;
        }
        parsedContent = parsed as Record<string, unknown>;
      } catch (err: any) {
        setJsonError(err?.message || 'Invalid JSON syntax.');
        return;
      }
    }

    setSubmitting(true);
    try {
      await onRevalidate(
        item.id,
        withEdits ? { title: editTitle, content: parsedContent } : undefined
      );
      if (withEdits) {
        setEditing(false);
      }
    } finally {
      setSubmitting(false);
    }
  };

  // Keep clean compact view for legacy manual review items with no persisted validation report
  if (!report && !hasFailures && !onRevalidate) {
    return null;
  }

  const scoreValue =
    typeof report?.score === 'number'
      ? report.score
      : typeof item.validationScore === 'number'
      ? item.validationScore
      : null;

  const containerCls = isDark
    ? 'mt-2 rounded-xl border border-slate-800 bg-slate-950/60 p-3 space-y-2.5 text-xs'
    : 'mt-2 rounded-xl border border-stone-200 bg-white p-3 space-y-2.5 text-xs';

  const mutedCls = isDark ? 'text-slate-400' : 'text-stone-500';
  const strongCls = isDark ? 'text-slate-200' : 'text-stone-800';

  return (
    <div className={containerCls} data-testid={`validation-panel-${item.id}`}>
      {/* Header status & action bar */}
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-2">
          {report || hasFailures ? (
            hasFailures ? (
              <Badge variant="rose" size="sm">
                <ShieldAlert className="w-3 h-3 mr-1 inline" />
                Validation Failed — Blocked
              </Badge>
            ) : warningIssues.length > 0 ? (
              <Badge variant="amber" size="sm">
                <AlertTriangle className="w-3 h-3 mr-1 inline" />
                Passed with Warnings ({warningIssues.length})
              </Badge>
            ) : (
              <Badge variant="emerald" size="sm">
                <CheckCircle2 className="w-3 h-3 mr-1 inline" />
                Validation Passed
              </Badge>
            )
          ) : (
            <Badge variant="slate" size="sm">
              Not yet validated
            </Badge>
          )}

          {scoreValue !== null && (
            <span className={`font-mono text-[11px] font-semibold ${strongCls}`}>
              Score: {scoreValue}/100
            </span>
          )}

          {(report?.validator_version || item.validatorVersion) && (
            <span className={`font-mono text-[10px] ${mutedCls}`}>
              v{report?.validator_version || item.validatorVersion}
            </span>
          )}

          {(errorIssues.length > 0 || warningIssues.length > 0 || infoIssues.length > 0) && (
            <span className={`text-[11px] ${mutedCls}`}>
              {errorIssues.length} error(s) · {warningIssues.length} warning(s)
              {infoIssues.length > 0 ? ` · ${infoIssues.length} note(s)` : ''}
            </span>
          )}
        </div>

        <div className="flex items-center gap-1.5">
          {onRevalidate && item.status === 'pending' && (
            <>
              <Button
                type="button"
                variant="outline"
                size="sm"
                onClick={() => handleRunRevalidate(false)}
                disabled={submitting}
                className="text-[11px] px-2 py-1 h-7 cursor-pointer"
              >
                <RefreshCw className={`w-3 h-3 mr-1 ${submitting ? 'animate-spin' : ''}`} />
                Re-validate
              </Button>
              <Button
                type="button"
                variant="outline"
                size="sm"
                onClick={handleOpenEdit}
                className="text-[11px] px-2 py-1 h-7 cursor-pointer"
              >
                <Edit3 className="w-3 h-3 mr-1" />
                {editing ? 'Close Editor' : 'Edit & Re-validate'}
              </Button>
            </>
          )}

          {(issues.length > 0 || (report?.checks && Object.keys(report.checks).length > 0)) && (
            <button
              type="button"
              onClick={() => setExpanded(prev => !prev)}
              className={`inline-flex items-center gap-1 text-[11px] font-semibold px-2 py-1 rounded-lg cursor-pointer ${
                isDark
                  ? 'text-slate-300 hover:bg-slate-800'
                  : 'text-stone-600 hover:bg-stone-100'
              }`}
            >
              {expanded ? (
                <>
                  Hide Details <ChevronUp className="w-3 h-3" />
                </>
              ) : (
                <>
                  Show Details <ChevronDown className="w-3 h-3" />
                </>
              )}
            </button>
          )}
        </div>
      </div>

      {/* Expandable layer checks + actionable issues */}
      {expanded && report && (
        <div className="space-y-2 pt-1">
          {report.checks && Object.keys(report.checks).length > 0 && (
            <div className="flex flex-wrap gap-1.5">
              {Object.values(report.checks).map(chk => (
                <span
                  key={chk.name}
                  title={chk.summary}
                  className={`inline-flex items-center gap-1 px-2 py-0.5 rounded-md text-[10px] font-mono border ${
                    !chk.passed
                      ? isDark
                        ? 'bg-rose-950/60 border-rose-800 text-rose-300'
                        : 'bg-rose-50 border-rose-200 text-rose-800'
                      : chk.warning_count > 0
                      ? isDark
                        ? 'bg-amber-950/50 border-amber-800 text-amber-300'
                        : 'bg-amber-50 border-amber-200 text-amber-800'
                      : isDark
                      ? 'bg-emerald-950/50 border-emerald-800 text-emerald-300'
                      : 'bg-emerald-50 border-emerald-200 text-emerald-800'
                  }`}
                >
                  {chk.name}: {chk.passed ? 'ok' : `${chk.error_count} err`}
                  {chk.warning_count > 0 ? ` (${chk.warning_count} warn)` : ''}
                </span>
              ))}
            </div>
          )}

          {issues.length > 0 && (
            <ul className="space-y-1.5">
              {issues.map((issue, idx) => {
                const isErr = issue.severity === 'error';
                const isWarn = issue.severity === 'warning';
                const rowStyle = isErr
                  ? isDark
                    ? 'bg-rose-950/40 border-rose-900/60 text-rose-200'
                    : 'bg-rose-50 border-rose-200 text-rose-900'
                  : isWarn
                  ? isDark
                    ? 'bg-amber-950/30 border-amber-900/50 text-amber-200'
                    : 'bg-amber-50 border-amber-200 text-amber-900'
                  : isDark
                  ? 'bg-sky-950/30 border-sky-900/50 text-sky-200'
                  : 'bg-sky-50 border-sky-200 text-sky-900';

                return (
                  <li
                    key={`${issue.rule}-${issue.location}-${idx}`}
                    className={`rounded-lg border px-2.5 py-2 space-y-0.5 ${rowStyle}`}
                  >
                    <div className="flex flex-wrap items-center gap-1.5 font-mono text-[10px] font-bold">
                      {isErr ? (
                        <ShieldAlert className="w-3 h-3 shrink-0" />
                      ) : isWarn ? (
                        <AlertTriangle className="w-3 h-3 shrink-0" />
                      ) : (
                        <Info className="w-3 h-3 shrink-0" />
                      )}
                      <span>[{issue.location}]</span>
                      <span className="opacity-80">{issue.rule}</span>
                    </div>
                    <div className="text-xs leading-snug">{issue.message}</div>
                    {issue.suggestion && (
                      <div className="text-[11px] opacity-85">
                        Suggested fix: {issue.suggestion}
                      </div>
                    )}
                  </li>
                );
              })}
            </ul>
          )}

          {report.ai_evaluation?.enabled && report.ai_evaluation.status === 'completed' && (
            <div
              className={`rounded-lg border p-2.5 space-y-1 ${
                isDark
                  ? 'bg-indigo-950/30 border-indigo-900/50 text-indigo-200'
                  : 'bg-indigo-50 border-indigo-200 text-indigo-950'
              }`}
            >
              <div className="flex items-center gap-1.5 text-[11px] font-bold">
                <Sparkles className="w-3.5 h-3.5" />
                Optional AI Quality Evaluation ({report.ai_evaluation.provider_id} /{' '}
                {report.ai_evaluation.model_id})
              </div>
              <div className="flex flex-wrap gap-3 font-mono text-[11px]">
                <span>Naturalness: {report.ai_evaluation.naturalness_score}/10</span>
                <span>Clarity: {report.ai_evaluation.clarity_score}/10</span>
                <span>CEFR Fit: {report.ai_evaluation.cefr_appropriateness_score}/10</span>
                <span>Pedagogy: {report.ai_evaluation.pedagogical_usefulness_score}/10</span>
              </div>
              {report.ai_evaluation.overall_notes && (
                <div className="text-[11px] opacity-90">{report.ai_evaluation.overall_notes}</div>
              )}
            </div>
          )}
        </div>
      )}

      {/* Inline Edit & Re-validate Drawer */}
      {editing && onRevalidate && (
        <div
          className={`pt-2 border-t space-y-2 ${
            isDark ? 'border-slate-800' : 'border-stone-200'
          }`}
        >
          <div className="space-y-1">
            <label
              htmlFor={`draft-title-${item.id}`}
              className={`block text-[11px] font-semibold ${strongCls}`}
            >
              Draft Title / Term
            </label>
            <input
              id={`draft-title-${item.id}`}
              type="text"
              value={editTitle}
              onChange={e => setEditTitle(e.target.value)}
              className={`w-full rounded-lg border px-2.5 py-1.5 text-xs ${
                isDark
                  ? 'bg-slate-900 border-slate-700 text-slate-100'
                  : 'bg-stone-50 border-stone-300 text-stone-900'
              }`}
            />
          </div>

          {editJson !== '' && (
            <div className="space-y-1">
              <label
                htmlFor={`draft-json-${item.id}`}
                className={`block text-[11px] font-semibold ${strongCls}`}
              >
                Draft JSON Content (meta &amp; body)
              </label>
              <textarea
                id={`draft-json-${item.id}`}
                rows={7}
                value={editJson}
                onChange={e => setEditJson(e.target.value)}
                className={`w-full rounded-lg border px-2.5 py-1.5 font-mono text-[11px] ${
                  isDark
                    ? 'bg-slate-900 border-slate-700 text-slate-100'
                    : 'bg-stone-50 border-stone-300 text-stone-900'
                }`}
              />
            </div>
          )}

          {jsonError && <div className="text-[11px] text-rose-500 font-semibold">{jsonError}</div>}

          <div className="flex items-center justify-end gap-2">
            <Button
              type="button"
              variant="outline"
              size="sm"
              onClick={() => setEditing(false)}
              className="text-xs cursor-pointer"
            >
              Cancel
            </Button>
            <Button
              type="button"
              variant="primary"
              size="sm"
              disabled={submitting}
              onClick={() => handleRunRevalidate(true)}
              className="text-xs cursor-pointer"
            >
              {submitting ? 'Re-validating...' : 'Save & Re-validate'}
            </Button>
          </div>
        </div>
      )}
    </div>
  );
};
