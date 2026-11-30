import React from 'react';
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { I18nProvider } from '../i18n/i18nContext';
import { LanguageDetector } from '../i18n/languageDetector';
import i18n from '../i18n/config';
import { AdminWorkbench } from '../features/admin/AdminWorkbench';
import { adminService } from '../services/adminService';
import { authService } from '../services/auth';
import type { PendingContentItem } from '../types';

describe('Admin Review Validation Feedback & Re-validation UI', () => {
  beforeEach(async () => {
    vi.clearAllMocks();
    localStorage.clear();
    LanguageDetector.persistSelection('en');
    await i18n.changeLanguage('en');
    await authService.signIn('admin@polyglot.dev', 'AdminPass123!');
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it('displays actionable validation errors, disables Approve on failure, and enables Approve after re-validation', async () => {
    const failingItem: PendingContentItem = {
      id: 'rev-val-1',
      type: 'poetry',
      titleOrTerm: 'Maré Calma',
      language: 'pt',
      explanationLanguage: 'en',
      cefrLevel: 'B1',
      source: 'gemini',
      status: 'pending',
      validationPassed: false,
      validationScore: 35,
      validatorVersion: '2.0.0',
      validationReport: {
        passed: false,
        score: 35,
        validator_version: '2.0.0',
        errors: ['[copyright] Poetry copyright statement cannot be empty. (poetry.missing_provenance)'],
        warnings: ['Poetry content lacks structured meta.provenance metadata.'],
        issues: [
          {
            location: 'copyright',
            severity: 'error',
            rule: 'poetry.missing_provenance',
            message: 'Poetry copyright statement cannot be empty.',
            suggestion: 'Specify original authorship or verified public-domain attribution.',
            layer: 'content_specific',
          },
          {
            location: 'meta.provenance',
            severity: 'warning',
            rule: 'poetry.provenance_metadata_recommended',
            message: 'Poetry content lacks structured meta.provenance metadata.',
            suggestion: 'Attach meta.provenance for auditability.',
            layer: 'content_specific',
          },
        ],
        checks: {
          structural: { name: 'structural', passed: true, error_count: 0, warning_count: 0, info_count: 0, summary: 'OK' },
          content_specific: { name: 'content_specific', passed: false, error_count: 1, warning_count: 1, info_count: 0, summary: '1 error' },
        },
      },
      draftPayload: {
        content_type: 'poetry',
        title: 'Maré Calma',
        content: {
          meta: {
            content_type: 'poetry',
            target_language: 'pt',
            explanation_language: 'en',
            cefr_level: 'B1',
            title: 'Maré Calma',
            summary: 'Original poem.',
          },
          lines: ['Na areia fria ficam os passos lentos.'],
          interpretation: 'Coastal reflection.',
          copyright: '',
        },
      },
    };

    const passingItem: PendingContentItem = {
      ...failingItem,
      validationPassed: true,
      validationScore: 100,
      validationReport: {
        passed: true,
        score: 100,
        validator_version: '2.0.0',
        errors: [],
        warnings: [],
        issues: [],
        checks: {
          structural: { name: 'structural', passed: true, error_count: 0, warning_count: 0, info_count: 0, summary: 'OK' },
          content_specific: { name: 'content_specific', passed: true, error_count: 0, warning_count: 0, info_count: 0, summary: 'OK' },
        },
      },
    };

    vi.spyOn(adminService, 'getContentReviewQueue').mockResolvedValue([failingItem]);
    const revalSpy = vi.spyOn(adminService, 'revalidateReviewItem').mockResolvedValue(passingItem);
    const approveSpy = vi.spyOn(adminService, 'approveContentItem').mockResolvedValue(true);

    render(
      <I18nProvider>
        <AdminWorkbench initialTab="review" />
      </I18nProvider>
    );

    expect(await screen.findByText('Maré Calma')).toBeDefined();
    expect(screen.getByText(/Validation Failed — Blocked/i)).toBeDefined();
    expect(screen.getByText(/Score: 35\/100/i)).toBeDefined();
    expect(screen.getByText(/Poetry copyright statement cannot be empty\./i)).toBeDefined();
    expect(screen.getByText(/Suggested fix: Specify original authorship/i)).toBeDefined();

    // Approve button must be disabled while validation is failing
    const approveBtn = screen.getByRole('button', { name: /Approve/i }) as HTMLButtonElement;
    expect(approveBtn.disabled).toBe(true);

    // Edit & Re-validate unlocks Approve once passing
    fireEvent.click(screen.getByRole('button', { name: /Edit & Re-validate/i }));
    const textarea = screen.getByLabelText(/Draft JSON Content/i) as HTMLTextAreaElement;
    const edited = JSON.parse(textarea.value);
    edited.copyright = 'Original work created for Lexilume.';
    fireEvent.change(textarea, { target: { value: JSON.stringify(edited) } });

    fireEvent.click(screen.getByRole('button', { name: /Save & Re-validate/i }));

    await waitFor(() => {
      expect(revalSpy).toHaveBeenCalledTimes(1);
      expect(screen.getByText(/Validation Passed/i)).toBeDefined();
    });

    const unlockedApprove = screen.getByRole('button', { name: /Approve/i }) as HTMLButtonElement;
    expect(unlockedApprove.disabled).toBe(false);
    fireEvent.click(unlockedApprove);

    await waitFor(() => {
      expect(approveSpy).toHaveBeenCalledWith('rev-val-1');
    });
  });

  it('keeps Approve enabled when item passes with advisory warnings', async () => {
    const warnItem: PendingContentItem = {
      id: 'rev-warn-1',
      type: 'cultural_article',
      titleOrTerm: 'Fado em Coimbra',
      language: 'pt',
      cefrLevel: 'B2',
      source: 'groq',
      status: 'pending',
      validationPassed: true,
      validationScore: 92,
      validationReport: {
        passed: true,
        score: 92,
        validator_version: '2.0.0',
        errors: [],
        warnings: ['Cultural article generalization check.'],
        issues: [
          {
            location: 'article_body',
            severity: 'warning',
            rule: 'cultural_article.cultural_generalization',
            message: 'Cultural article generalization check.',
            suggestion: 'Use nuanced cultural framing.',
            layer: 'content_specific',
          },
        ],
      },
    };

    vi.spyOn(adminService, 'getContentReviewQueue').mockResolvedValue([warnItem]);
    render(
      <I18nProvider>
        <AdminWorkbench initialTab="review" />
      </I18nProvider>
    );

    expect(await screen.findByText('Fado em Coimbra')).toBeDefined();
    expect(screen.getByText(/Passed with Warnings \(1\)/i)).toBeDefined();
    const approveBtn = screen.getByRole('button', { name: /Approve/i }) as HTMLButtonElement;
    expect(approveBtn.disabled).toBe(false);
  });
});
