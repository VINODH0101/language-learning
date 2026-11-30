/**
 * Lexilume — Administrative & Operational Domain Types
 */

import { Language, ExplanationLanguage, CEFRLevel } from './index';

export type AdminPillarTab =
  | 'overview'
  | 'users'
  | 'review'
  | 'daily_content'
  | 'operations'
  | 'audit';

export type ContentReviewType =
  | 'vocabulary'
  | 'reading'
  | 'exercise'
  | 'dialogue'
  | 'story'
  | 'conversation'
  | 'poetry'
  | 'grammar'
  | 'academic_essay'
  | 'cultural_article'
  | 'practice';
export type ContentReviewStatus = 'pending' | 'approved' | 'rejected';

export type ValidationSeverity = 'error' | 'warning' | 'info';

export interface ValidationIssue {
  location: string;
  field?: string;
  severity: ValidationSeverity;
  rule: string;
  message: string;
  suggestion?: string | null;
  layer?: string;
}

export interface ValidationCheckResult {
  name: string;
  passed: boolean;
  error_count: number;
  warning_count: number;
  info_count: number;
  summary: string;
  metrics?: Record<string, unknown>;
}

export interface AIEvaluationOutcome {
  enabled: boolean;
  status: string;
  provider_id?: string | null;
  model_id?: string | null;
  naturalness_score?: number | null;
  clarity_score?: number | null;
  cefr_appropriateness_score?: number | null;
  pedagogical_usefulness_score?: number | null;
  cultural_sensitivity_notes?: string[];
  factual_uncertainty_flags?: string[];
  overall_notes?: string | null;
  error?: string | null;
}

export interface ValidationReport {
  passed: boolean;
  score?: number | null;
  errors: string[];
  warnings: string[];
  info?: string[];
  issues?: ValidationIssue[];
  checks?: Record<string, ValidationCheckResult>;
  validator_version?: string;
  content_type?: string;
  target_language?: string;
  explanation_language?: string;
  cefr_level?: string;
  ai_evaluation?: AIEvaluationOutcome | null;
}

export interface PendingContentItem {
  id: string;
  type: ContentReviewType;
  titleOrTerm: string;
  language: Language | string;
  explanationLanguage?: ExplanationLanguage | string;
  cefrLevel: CEFRLevel | string;
  source: string;
  status: ContentReviewStatus;
  reasonFlagged?: string;
  reviewedBy?: string;
  reviewedAt?: string;
  createdAt?: string;
  validationPassed?: boolean;
  validationScore?: number | null;
  validatorVersion?: string | null;
  lastValidatedAt?: string | null;
  validationReport?: ValidationReport | null;
  draftPayload?: Record<string, unknown> | null;
}

export type JobStatus = 'pending' | 'processing' | 'completed' | 'failed';

export interface FailedJobItem {
  id: string;
  jobType: string;
  language: Language | string;
  cefrLevel: CEFRLevel | string;
  status: JobStatus;
  errorReason: string;
  retryCount: number;
  maxRetries: number;
  payload?: Record<string, unknown>;
  lastRunAt: string;
  createdAt: string;
}

export interface AdminOverviewMetrics {
  totalUsers: number;
  activeUsers: number;
  totalCompletedLessons: number;
  activePoemsCount: number;
  activeConversationsCount: number;
  healthyProvidersCount: number;
  totalProvidersCount: number;
  pendingReviewCount: number;
  failedJobsCount: number;
  lastUpdated: string;
}
