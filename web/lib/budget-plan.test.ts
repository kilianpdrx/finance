import { describe, it, expect } from 'vitest';
import {
  addLine, amountToCents, barFill, centsToAmount, clearDetail, draftAmountCents, draftsFromPlan, draftsToPayload, eligibleCategories,
  fillWithTypical, fitsKind, isDetailed, isMinimum, monthPace, moveCategory, planTotals, removeLine, setCategoryAmount, setLine, standing,
  type DraftEnvelope,
} from './budget-plan';
import {
  detailDiffers, envelopeSelection, evolutionSelection, monthAdd, monthPhrase, monthTitle, planInForce, planMonths, setStartPart, startYears,
} from './budget-plan';
import { cellTransactions, monthSpan, periodRange } from './budget';

describe('budget-plan.ts', () => {
  describe('monthPace', () => {
    it('places today inside the current month', () => {
      expect(monthPace('2026-10', new Date(2026, 9, 9))).toBeCloseTo(9 / 31);
      expect(monthPace('2026-02', new Date(2026, 1, 28))).toBe(1);      // last day of a 28-day month
    });

    it('reads a past month as over and a future one as not started', () => {
      expect(monthPace('2026-09', new Date(2026, 9, 9))).toBe(1);
      expect(monthPace('2025-12', new Date(2026, 0, 3))).toBe(1);
      expect(monthPace('2026-11', new Date(2026, 9, 9))).toBe(0);
    });
  });

  describe('standing', () => {
    it('a ceiling is over once exceeded, whatever the day', () => {
      expect(standing('expense', 400_00, 400_00, false)).toBe('ok');
      expect(standing('expense', 400_01, 400_00, false)).toBe('over');
      expect(standing('unplanned', 900_00, 150_00, true)).toBe('over');
    });

    it('a minimum is short only when the month is over', () => {
      expect(isMinimum('income') && isMinimum('goal')).toBe(true);
      expect(isMinimum('expense') || isMinimum('unplanned')).toBe(false);
      expect(standing('income', 2450_00, 2900_00, false)).toBe('ok');     // still time
      expect(standing('income', 2450_00, 2900_00, true)).toBe('short');
      expect(standing('goal', 300_00, 300_00, false)).toBe('reached');
    });

    it('says nothing without a target', () => {
      expect(standing('expense', 500_00, null, true)).toBe('none');
      expect(standing('income', 0, undefined, true)).toBe('none');
    });
  });

  it('fills a bar up to its end, never past it', () => {
    expect(barFill(286_00, 400_00)).toBeCloseTo(71.5);
    expect(barFill(900_00, 400_00)).toBe(100);
    expect(barFill(0, 0)).toBe(0);
    expect(barFill(50_00, 0)).toBe(100);       // spending with nothing planned
  });

  it('adds up what the plan assigns, and what it leaves', () => {
    const totals = planTotals([
      { kind: 'income', amount_cents: 2900_00 },
      { kind: 'expense', amount_cents: 1150_00 },
      { kind: 'expense', amount_cents: 800_00 },
      { kind: 'goal', amount_cents: 300_00 },
      { kind: 'unplanned', amount_cents: 150_00 },
    ]);
    expect(totals).toEqual({ income: 2900_00, ceilings: 1950_00, goals: 300_00, provision: 150_00, unassigned: 500_00 });
    expect(planTotals([{ kind: 'expense', amount_cents: 100_00 }]).unassigned).toBe(-100_00);   // spends more than it earns
  });

  describe('the editor', () => {
    const drafts: DraftEnvelope[] = [
      { key: 'e1', id: 1, name: 'Courses', kind: 'expense', amount: '400', categoryIds: [10, 11], categoryAmounts: {}, lines: [], note: '' },
      { key: 'n2', id: null, name: ' Sorties ', kind: 'expense', amount: '152,50', categoryIds: [], categoryAmounts: {}, lines: [], note: '' },
      { key: 'e3', id: 3, name: 'Imprévus', kind: 'unplanned', amount: '', categoryIds: [99], categoryAmounts: {}, lines: [], note: '' },
    ];

    it('moves a category to one envelope, out of wherever it was', () => {
      const moved = moveCategory(drafts, 11, 'n2');
      expect(moved.map((d) => d.categoryIds)).toEqual([[10], [11], [99]]);
      expect(moveCategory(moved, 11, 'n2')[1].categoryIds).toEqual([11]);       // no duplicate
      expect(moveCategory(drafts, 10, null).map((d) => d.categoryIds)).toEqual([[11], [], [99]]);
      expect(drafts[0].categoryIds).toEqual([10, 11]);                          // the original is untouched
    });

    it('turns the working copy into what the API saves', () => {
      expect(draftsToPayload(drafts)).toEqual([
        { id: 1, name: 'Courses', kind: 'expense', amount_cents: 400_00, category_ids: [10, 11], note: null },
        { id: null, name: 'Sorties', kind: 'expense', amount_cents: 152_50, category_ids: [], note: null },
        { id: 3, name: 'Imprévus', kind: 'unplanned', amount_cents: 0, category_ids: [], note: null },   // the provision holds no category
      ]);
    });

    it('reads amounts as typed and writes them back plainly', () => {
      expect([amountToCents('1 850'), amountToCents('12,5'), amountToCents('abc'), amountToCents('-4')]).toEqual([1850_00, 12_50, 0, 0]);
      expect([centsToAmount(400_00), centsToAmount(152_50), centsToAmount(0)]).toEqual(['400', '152,50', '0']);
    });

    it('starts from a plan or a proposal', () => {
      const out = draftsFromPlan({ envelopes: [
        { id: 7, name: 'Courses', kind: 'expense', amount_cents: 410_00, category_ids: [10, 11],
          categories: [{ category_id: 10, amount_cents: 260_00 }, { category_id: 11, amount_cents: null }] },
        { id: null, name: 'Imprévus', kind: 'unplanned', amount_cents: 300_00, category_ids: [] },
      ] as never });
      expect(out.map((d) => [d.key, d.id, d.amount])).toEqual([['e7', 7, '410'], ['p1', null, '300']]);
      expect(out.map((d) => d.categoryAmounts)).toEqual([{ 10: '260' }, {}]);      // a category without an amount has no line
    });

    describe('the detail, category by category', () => {
      const daily: DraftEnvelope = { key: 'e1', id: 1, name: 'Quotidien', kind: 'expense', amount: '400', categoryIds: [10, 11, 12], categoryAmounts: {}, lines: [], note: '' };
      const lined: DraftEnvelope = { ...daily, categoryAmounts: { 10: '260', 11: '', 12: '0' } };

      it('an envelope is the sum of its lines as soon as it has one', () => {
        expect([isDetailed(daily), draftAmountCents(daily)]).toEqual([false, 400_00]);
        expect([isDetailed(lined), draftAmountCents(lined)]).toEqual([true, 260_00]);        // "400" is no longer read
        expect(isDetailed({ ...daily, categoryAmounts: { 10: '  ' } })).toBe(false);         // an emptied cell is no line
        expect(isDetailed({ ...daily, categoryAmounts: { 12: '0' } })).toBe(true);           // a typed 0 is one
        expect(isDetailed({ ...daily, categoryAmounts: { 99: '50' } })).toBe(false);         // a line of a category that left
        expect(isDetailed({ ...lined, kind: 'unplanned' })).toBe(false);
      });

      it('types an amount on the line of whichever envelope holds the category', () => {
        const other: DraftEnvelope = { key: 'e2', id: 2, name: 'Logement', kind: 'expense', amount: '800', categoryIds: [20], categoryAmounts: {}, lines: [], note: '' };
        const next = setCategoryAmount([daily, other], 11, '95,50');
        expect(next.map((d) => d.categoryAmounts)).toEqual([{ 11: '95,50' }, {}]);
        expect(draftAmountCents(next[0])).toBe(95_50);
        expect(daily.categoryAmounts).toEqual({});                                           // the original is untouched
      });

      it('saves the lines, and only the lines someone typed', () => {
        expect(draftsToPayload([lined, daily])).toEqual([
          { id: 1, name: 'Quotidien', kind: 'expense', amount_cents: 260_00, category_ids: [10, 11, 12], note: null,
            category_amounts: { 10: 260_00, 12: 0 }, lines: [] },
          { id: 1, name: 'Quotidien', kind: 'expense', amount_cents: 400_00, category_ids: [10, 11, 12], note: null },
        ]);
      });

      it('a line follows its category only into an envelope planned line by line', () => {
        const plain: DraftEnvelope = { key: 'e2', id: 2, name: 'Loisirs', kind: 'expense', amount: '150', categoryIds: [20], categoryAmounts: {}, lines: [], note: '' };
        const detailed: DraftEnvelope = { ...plain, key: 'e3', id: 3, categoryAmounts: { 20: '90' } };

        const intoPlain = moveCategory([lined, plain], 10, 'e2');
        expect(intoPlain[0].categoryAmounts).toEqual({ 11: '', 12: '0' });
        expect([intoPlain[1].categoryIds, intoPlain[1].categoryAmounts, draftAmountCents(intoPlain[1])]).toEqual([[20, 10], {}, 150_00]);

        const intoDetailed = moveCategory([lined, detailed], 10, 'e3');
        expect([intoDetailed[1].categoryAmounts, draftAmountCents(intoDetailed[1])]).toEqual([{ 20: '90', 10: '260' }, 350_00]);
        expect(draftAmountCents(intoDetailed[0])).toBe(0);                                   // still detailed: its "0" line remains

        expect(moveCategory([lined], 10, null)[0].categoryAmounts).toEqual({ 11: '', 12: '0' });   // out of every envelope
      });

      it('starts a detail from the typical months, and goes back to one figure', () => {
        const typical = new Map<number, number | null>([[10, 263_40], [11, 41_60], [12, null]]);
        const filled = fillWithTypical(daily, (id) => typical.get(id));
        expect(filled.categoryAmounts).toEqual({ 10: '263', 11: '42', 12: '0' });
        expect(draftAmountCents(filled)).toBe(305_00);

        const back = clearDetail(filled);
        expect([back.categoryAmounts, back.amount, isDetailed(back)]).toEqual([{}, '305', false]);   // keeps what the lines added up to
      });
    });

    describe('sub-lines that are not categories', () => {
      const invest: DraftEnvelope = { key: 'e5', id: 5, name: 'Investissements', kind: 'goal', amount: '999', categoryIds: [30], categoryAmounts: {}, lines: [], note: '' };

      it('make the envelope their sum, with or without category lines', () => {
        const split = addLine(addLine(invest, 'Épargne'), 'Actions');
        const [savings, shares] = split.lines;
        const typed = setLine(setLine(split, savings.key, { amount: '500' }), shares.key, { amount: '300' });
        expect([isDetailed(typed), draftAmountCents(typed)]).toEqual([true, 800_00]);       // "999" is no longer read
        expect([isDetailed(addLine(invest)), draftAmountCents(addLine(invest))]).toEqual([true, 0]);   // a new, empty one
        expect(draftAmountCents({ ...typed, categoryAmounts: { 30: '100' } })).toBe(900_00);  // both kinds add up
        expect(draftAmountCents(removeLine(typed, savings.key))).toBe(300_00);
        expect(invest.lines).toEqual([]);                                                     // the original is untouched
      });

      it('are saved in their order, and go with « Revenir à un seul montant »', () => {
        const typed = { ...invest, note: 'ETF le 5', lines: [{ key: 'a', name: ' Épargne ', amount: '500' }, { key: 'b', name: 'Actions', amount: '' }] };
        expect(draftsToPayload([typed])).toEqual([{
          id: 5, name: 'Investissements', kind: 'goal', amount_cents: 500_00, category_ids: [30], note: 'ETF le 5',
          category_amounts: {}, lines: [{ name: 'Épargne', amount_cents: 500_00 }, { name: 'Actions', amount_cents: 0 }],
        }]);
        const back = clearDetail(typed);
        expect([back.lines, back.amount, isDetailed(back)]).toEqual([[], '500', false]);
      });

      it('let a category line follow its category into an envelope they detail', () => {
        const courses: DraftEnvelope = { key: 'e6', id: 6, name: 'Courses', kind: 'goal', amount: '', categoryIds: [31], categoryAmounts: { 31: '40' }, lines: [], note: '' };
        const withLines = { ...invest, lines: [{ key: 'a', name: 'Épargne', amount: '500' }] };
        const moved = moveCategory([courses, withLines], 31, 'e5');
        expect([moved[1].categoryAmounts, draftAmountCents(moved[1])]).toEqual([{ 31: '40' }, 540_00]);
      });

      it('come back from the plan with its notes', () => {
        const [out] = draftsFromPlan({ envelopes: [
          { id: 5, name: 'Investissements', kind: 'goal', amount_cents: 800_00, category_ids: [30], categories: [], note: 'ETF le 5',
            lines: [{ id: 41, name: 'Épargne', amount_cents: 500_00 }, { id: 42, name: 'Actions', amount_cents: 300_00 }] },
        ] as never });
        expect(out.lines).toEqual([{ key: 'l41', name: 'Épargne', amount: '500' }, { key: 'l42', name: 'Actions', amount: '300' }]);
        expect([out.note, draftAmountCents(out)]).toEqual(['ETF le 5', 800_00]);
      });
    });

    it('offers leaves of this account, on the envelope own side', () => {
      const categories = [
        { id: 1, name: 'Maison', parent_id: null, account_id: null, archived: false, is_income: false },
        { id: 2, name: 'Bricolage', parent_id: 1, account_id: null, archived: false, is_income: false },
        { id: 3, name: 'Ancienne', parent_id: null, account_id: null, archived: true, is_income: false },
        { id: 4, name: 'Ailleurs', parent_id: null, account_id: 8, archived: false, is_income: false },
        { id: 5, name: 'Ici', parent_id: null, account_id: 7, archived: false, is_income: false },
        { id: 6, name: 'Salaire', parent_id: null, account_id: null, archived: false, is_income: true },
      ];
      const offered = eligibleCategories(categories, 7);
      expect(offered.map((c) => c.id)).toEqual([2, 5, 6]);            // not the parent, the archived one, another account's
      expect(offered.filter((c) => fitsKind(c, 'income')).map((c) => c.id)).toEqual([6]);
      expect(offered.filter((c) => fitsKind(c, 'goal')).map((c) => c.id)).toEqual([2, 5]);
      expect(offered.some((c) => fitsKind(c, 'unplanned'))).toBe(false);
    });
  });
});

describe('le début du plan', () => {
  const today = new Date(2026, 10, 10);
  it('propose les années de la première transaction à aujourd\'hui', () => {
    expect(startYears('2024-07', today)).toEqual([2024, 2025, 2026]);
    expect(startYears(null, today)).toEqual([2026]);
    expect(startYears('2025-01', today, '2023-04')).toEqual([2023, 2025, 2026]);   // a start already chosen stays offered
  });
  it('compose le mois et l\'année choisis séparément', () => {
    expect(setStartPart('', { month: '03' }, today)).toBe('2026-03');
    expect(setStartPart('', { year: '2025' }, today)).toBe('2025-01');
    expect(setStartPart('2025-06', { year: '2024' }, today)).toBe('2024-06');
    expect(setStartPart('2025-06', { month: '11' }, today)).toBe('2025-11');
  });
});

describe('le mois affiché dans le Plan', () => {
  it('avance et recule de mois en mois, années comprises', () => {
    expect(monthAdd('2026-11', 3)).toBe('2027-02');
    expect(monthAdd('2026-01', -1)).toBe('2025-12');
    expect(monthAdd('2026-06', -18)).toBe('2024-12');
  });

  it('propose de la première transaction du compte aux douze mois du tableau', () => {
    const months = planMonths('2026-12', '2026-03', null);
    expect(months[0]).toBe('2026-03');
    expect(months.at(-1)).toBe('2027-11');                         // the budget table's window: 11 months ahead
    expect(months).toHaveLength(10 + 11);
    expect(new Set(months).size).toBe(months.length);
    expect(planMonths('2026-12', '2026-03', '2025-11')[0]).toBe('2025-11');   // a start before the first transaction
    expect(planMonths('2026-12', null, null, 0)).toEqual(['2026-12']);       // no transaction yet
  });

  it('nomme le mois en titre et dans une phrase', () => {
    expect(monthTitle('2026-12')).toBe('Décembre 2026');
    expect(monthTitle('2027-08')).toBe('Août 2027');
    expect(monthPhrase('2026-12', '2026-12')).toBe('ce mois-ci');
    expect(monthPhrase('2026-03', '2026-12')).toBe('en mars 2026');
    expect(monthPhrase('2027-01', '2026-12')).toBe('en janvier 2027');
  });

  it('avant le plan, rien n\'est comparé', () => {
    expect(planInForce([{ in_force: false }, { in_force: false }])).toBe(false);
    expect(planInForce([{ in_force: false }, { in_force: true }])).toBe(true);
    expect(planInForce([])).toBe(false);
  });

  it('signale un détail d\'aujourd\'hui qui ne fait pas le montant du mois', () => {
    const e = {
      detailed: true, in_force: true, amount_cents: 500_00,
      categories: [{ category_id: 1, amount_cents: 300_00 }, { category_id: 2, amount_cents: null }],
      lines: [{ id: 1, name: 'Épargne', amount_cents: 200_00 }],
    } as unknown as Parameters<typeof detailDiffers>[0];
    expect(detailDiffers(e)).toBe(false);                          // 300 + 200: the month's amount
    expect(detailDiffers({ ...e, amount_cents: 450_00 })).toBe(true);
    expect(detailDiffers({ ...e, amount_cents: 450_00, in_force: false })).toBe(false);   // no amount that month: nothing to say
    expect(detailDiffers({ ...e, amount_cents: 450_00, detailed: false })).toBe(false);
  });
});

describe('les transactions d\'une enveloppe, comme le plan les compte', () => {
  // A month of one account; the request already left out the internal transfers.
  const txns = [
    { id: 1, category_id: 10, account_id: 1, is_debit: true, is_unplanned: null, amount_cents: 60_00 },
    { id: 2, category_id: 10, account_id: 1, is_debit: false, is_unplanned: null, amount_cents: 12_00 },   // a refund: counted, as in the table
    { id: 3, category_id: 10, account_id: 1, is_debit: true, is_unplanned: true, amount_cents: 900_00 },  // marked: the provision's
    { id: 4, category_id: 11, account_id: 1, is_debit: true, is_unplanned: false, amount_cents: 45_00 },  // « c'est normal »: stays
    { id: 5, category_id: 12, account_id: 1, is_debit: true, is_unplanned: true, amount_cents: 300_00 },  // marked, another category
    { id: 6, category_id: null, account_id: 1, is_debit: true, is_unplanned: true, amount_cents: 80_00 }, // marked, no category
    { id: 7, category_id: 12, account_id: 1, is_debit: true, is_unplanned: null, amount_cents: 70_00 },   // outside the envelope
    { id: 8, category_id: 10, account_id: 1, is_debit: false, is_unplanned: true, amount_cents: 5_00 },   // a credit is never « imprévu »
  ];
  const listed = (sel: { categoryIds: number[]; unplanned?: 'only' | 'exclude' }) =>
    cellTransactions(txns, sel.categoryIds, null, sel.unplanned);
  const ids = (rows: { id: number }[]) => rows.map((r) => r.id);
  const sum = (rows: { amount_cents: number }[]) => rows.reduce((s, r) => s + r.amount_cents, 0);

  const courses = envelopeSelection({ rowKey: 'envelope-3', name: 'Courses', kind: 'expense', categoryIds: [10, 11] }, '2026-06');
  const provision = envelopeSelection({ rowKey: 'unplanned', name: 'Imprévus', kind: 'unplanned', categoryIds: [] }, '2026-06');

  it('une enveloppe : ses catégories, sans les dépenses marquées « imprévu »', () => {
    expect(ids(listed(courses))).toEqual([1, 2, 4, 8]);
    expect(sum(listed(courses))).toBe(60_00 + 12_00 + 45_00 + 5_00);   // what `realised_cents` adds up
    expect(courses).toMatchObject({ key: 'envelope-3:2026-06', period: '2026-06', label: 'Courses', unplanned: 'exclude' });
  });

  it('la provision : exactement les dépenses marquées, quelle que soit leur catégorie', () => {
    expect(ids(listed(provision))).toEqual([3, 5, 6]);
    expect(sum(listed(provision))).toBe(900_00 + 300_00 + 80_00);       // `unplanned_cents`
    expect(provision.unplanned).toBe('only');
  });

  it('Évolution liste ce que liste le Plan, pour le mois cliqué', () => {
    const row = { key: 'envelope-3', name: 'Courses', kind: 'expense', category_ids: [10, 11] };
    expect(evolutionSelection(row, '2026-06')).toEqual(courses);
    expect(evolutionSelection(row, '2026-05')?.period).toBe('2026-05');
    expect(evolutionSelection({ key: 'unplanned', name: 'Imprévus', kind: 'unplanned', category_ids: [] }, '2026-06')).toEqual(provision);
  });

  it('une ligne d\'Évolution liste tous les mois affichés, comme ses cellules réunies', () => {
    const row = { key: 'envelope-3', name: 'Courses', kind: 'expense', category_ids: [10, 11] };
    const months = ['2026-07', '2026-08', '2026-09', '2026-10', '2026-11', '2026-12'];
    const whole = evolutionSelection(row, monthSpan(months[0], months[months.length - 1]))!;
    expect(whole).toMatchObject({ key: 'envelope-3:2026-07..2026-12', period: '2026-07..2026-12', unplanned: 'exclude', categoryIds: [10, 11] });
    expect(periodRange(whole.period)).toEqual({ date_from: '2026-07-01', date_to: '2026-12-31' });   // the one request covers them all
    // Over the period's rows, the same filter as each month's: the list is the months' lists put together.
    const year = [
      { id: 1, date: '2026-07-04', category_id: 10, account_id: 1, is_debit: true, is_unplanned: null },
      { id: 2, date: '2026-10-14', category_id: 11, account_id: 1, is_debit: true, is_unplanned: true },
      { id: 3, date: '2026-12-02', category_id: 11, account_id: 1, is_debit: false, is_unplanned: null },
      { id: 4, date: '2026-09-09', category_id: 12, account_id: 1, is_debit: true, is_unplanned: null },
    ];
    const byMonth = months.flatMap((m) => {
      const sel = evolutionSelection(row, m)!;
      return cellTransactions(year.filter((t) => t.date.startsWith(m)), sel.categoryIds, null, sel.unplanned);
    });
    expect(cellTransactions(year, whole.categoryIds, null, whole.unplanned).map((t) => t.id).sort())
      .toEqual(byMonth.map((t) => t.id).sort());
    expect(byMonth.map((t) => t.id).sort()).toEqual([1, 3]);
  });

  it('les lignes qui ne sont pas une enveloppe ne listent rien', () => {
    for (const [key, kind] of [['outside_spent', 'outside'], ['outside_received', 'outside'], ['remainder', 'remainder']]) {
      expect(evolutionSelection({ key, name: key, kind, category_ids: [] }, '2026-06')).toBeNull();
    }
  });
});
