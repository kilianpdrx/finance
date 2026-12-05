import { describe, it, expect, vi, afterEach } from 'vitest';
import {
  buildMonths,
  cellDisplayValue,
  cellTransactions,
  cellType,
  parentSubtotalRow,
  monthSpan,
  periodLabel,
  periodRange,
  selectionAmounts,
  signClass,
  yearOf,
  type MergedBudget,
  type MergedCell,
  type MergedRow,
} from './budget';

/** Une cellule vide, surchargée champ par champ selon le cas testé. */
function cell(over: Partial<MergedCell> = {}): MergedCell {
  return {
    month: '2026-08',
    actual_cents: 0,
    expected_cents: 0,
    planned_cents: 0,
    planned_matched: false,
    planned_id: null,
    planned_count: 0,
    planned_state: 'none',
    planned_active_cents: 0,
    planned_entries: [],
    ...over,
  };
}

afterEach(() => vi.useRealTimers());

// L'état d'une prévision est décidé par l'API, entrée par entrée, chacune face aux
// transactions de SON compte (tests/test_planned_expenses.py) : la cellule ne
// voit que le total, qui mélange les comptes dans « Tous ». Ici, on vérifie
// seulement que l'écran lit cet état sans le recalculer.
describe('cellType — lit l’état décidé par l’API', () => {
  it('« planned » : une dépense prévue, sans transaction de son compte', () => {
    // Même avec une transaction d'un AUTRE compte dans la cellule (vue « Tous »).
    expect(cellType(cell({ planned_cents: 5000, planned_state: 'planned', planned_active_cents: 5000, actual_cents: 1350 }))).toBe('planned');
  });

  it('« confirm » : une transaction de son compte, d’un autre montant', () => {
    expect(cellType(cell({ planned_cents: 5000, actual_cents: 4800, planned_state: 'confirm' }))).toBe('confirm');
  });

  it('une prévision réglée (confirmée, ou au montant exact) ne réclame plus rien', () => {
    expect(cellType(cell({ planned_cents: 5000, actual_cents: 4800, planned_matched: true }))).toBe('regular');
    expect(cellType(cell({ planned_cents: 5000, actual_cents: 5000 }))).toBe('regular');
  });

  it('« manual » : ajustement saisi à la main', () => {
    expect(cellType(cell({ expected_cents: 2000 }))).toBe('manual');
  });

  it('« regular » : cellule ordinaire', () => {
    expect(cellType(cell({ actual_cents: 1234 }))).toBe('regular');
  });
});

describe('cellDisplayValue — le réalisé compte toujours', () => {
  it('additionne réalisé et ajustement manuel', () => {
    expect(cellDisplayValue(cell({ actual_cents: 1000, expected_cents: 250 }))).toBe(1250);
  });

  it('ajoute ce qui est encore prévu', () => {
    expect(cellDisplayValue(cell({ planned_cents: 5000, planned_state: 'planned', planned_active_cents: 5000 }))).toBe(5000);
    // « Tous » : l'achat d'un autre compte ET la prévision de celui-ci, encore à venir.
    expect(cellDisplayValue(cell({ actual_cents: 1350, planned_state: 'planned', planned_active_cents: 31000 }))).toBe(32350);
  });

  it('ne compte plus la prévision dès que la dépense de son compte existe', () => {
    // Le piège évité : additionner prévu ET réalisé, donc compter la dépense deux fois.
    expect(cellDisplayValue(cell({ planned_cents: 5000, actual_cents: 4800, planned_state: 'confirm' }))).toBe(4800);
  });

  it('ignore une prévision rapprochée même sans transaction visible', () => {
    expect(cellDisplayValue(cell({ planned_cents: 5000, planned_matched: true }))).toBe(0);
  });
});

describe('parentSubtotalRow', () => {
  const row = (name: string, cells: MergedCell[]): MergedRow => ({
    category_id: 1, category_name: name, category_color: '#000',
    is_investment: false, cells,
  });

  it('somme le parent et ses enfants, mois par mois', () => {
    const parent = row('Logement', [cell({ actual_cents: 100 }), cell({ actual_cents: 0 })]);
    const kids = [
      row('Loyer', [cell({ actual_cents: 90000 }), cell({ actual_cents: 90000 })]),
      row('Électricité', [cell({ actual_cents: 4500 }), cell({ actual_cents: 5200 })]),
    ];

    const totals = parentSubtotalRow(parent, kids).cells;
    expect(totals.map((c) => c.actual_cents)).toEqual([94600, 95200]);
  });

  it('applique la règle prévu/réalisé aux enfants aussi', () => {
    const parent = row('Logement', [cell()]);
    const kids = [row('Loyer', [cell({ planned_cents: 90000, actual_cents: 88000, planned_state: 'confirm' })])];

    // 88 000 (le réel), pas 178 000.
    expect(parentSubtotalRow(parent, kids).cells[0].actual_cents).toBe(88000);
  });

  it('neutralise prévu/manuel dans la ligne de sous-total', () => {
    // Le sous-total est déjà une valeur affichée : y laisser planned/expected
    // le ferait recompter à l'étage au-dessus.
    const parent = row('Logement', [cell({ expected_cents: 700 })]);
    const c = parentSubtotalRow(parent, []).cells[0];
    expect([c.expected_cents, c.planned_cents, c.planned_matched]).toEqual([0, 0, false]);
  });
});

describe('buildMonths', () => {
  it('produit une plage continue autour du mois courant', () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date(2026, 7, 15)); // août 2026
    expect(buildMonths(-2, 1)).toEqual(['2026-06', '2026-07', '2026-08', '2026-09']);
  });

  it('franchit les fins d’année', () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date(2026, 11, 3)); // décembre 2026
    expect(buildMonths(-1, 2)).toEqual(['2026-11', '2026-12', '2027-01', '2027-02']);
  });

  it('renvoie un seul mois quand début et fin coïncident', () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date(2026, 0, 31)); // 31 janvier : pas de débordement sur février
    expect(buildMonths(0, 0)).toEqual(['2026-01']);
  });
});

describe('yearOf', () => {
  it('extrait l’année d’un mois ISO', () => {
    expect(yearOf('2026-08')).toBe('2026');
  });
});


describe('signClass — couleur des lignes de solde', () => {
  it('rouge sous zéro, vert au-dessus, rien à zéro', () => {
    expect(signClass(-1)).toBe('text-negative');
    expect(signClass(1)).toBe('text-positive');
    expect(signClass(0)).toBe('');
  });
});

describe('periodRange — bornes d\'un mois ou d\'une année', () => {
  it('va jusqu\'au dernier jour du mois, années bissextiles comprises', () => {
    expect(periodRange('2026-09')).toEqual({ date_from: '2026-09-01', date_to: '2026-09-30' });
    expect(periodRange('2026-12')).toEqual({ date_from: '2026-12-01', date_to: '2026-12-31' });
    expect(periodRange('2026-02')).toEqual({ date_from: '2026-02-01', date_to: '2026-02-28' });
    expect(periodRange('2028-02')).toEqual({ date_from: '2028-02-01', date_to: '2028-02-29' });
  });

  it('couvre une suite de mois, du premier jour du premier au dernier jour du dernier', () => {
    expect(monthSpan('2026-07', '2026-12')).toBe('2026-07..2026-12');
    expect(monthSpan('2026-07', '2026-07')).toBe('2026-07');                 // a month alone stays a month
    expect(periodRange('2026-07..2026-12')).toEqual({ date_from: '2026-07-01', date_to: '2026-12-31' });
    expect(periodRange('2025-11..2026-02')).toEqual({ date_from: '2025-11-01', date_to: '2026-02-28' });
  });

  it('nomme la période dans le panneau', () => {
    expect(periodLabel('2026')).toBe('Année 2026');
    expect(periodLabel('2026-10')).toBe('oct. 2026');
    expect(periodLabel('2026-07..2026-12')).toBe('juil. – déc. 2026');
    expect(periodLabel('2025-11..2026-04')).toBe('nov. 2025 – avr. 2026');
  });

  it('couvre l\'année entière pour une colonne Total', () => {
    expect(periodRange('2026')).toEqual({ date_from: '2026-01-01', date_to: '2026-12-31' });
  });
});

describe('cellTransactions — les transactions derrière une cellule', () => {
  const txns = [
    { id: 1, category_id: 10, account_id: 1 },
    { id: 2, category_id: 11, account_id: 1 },
    { id: 3, category_id: 10, account_id: 2 },
    { id: 4, category_id: null, account_id: 1 },
    { id: 5, category_id: 12, account_id: 1 },
  ];
  const ids = (rows: { id: number }[]) => rows.map((r) => r.id);

  it('garde les catégories de la cellule (un parent apporte ses sous-catégories)', () => {
    expect(ids(cellTransactions(txns, [10], null))).toEqual([1, 3]);
    expect(ids(cellTransactions(txns, [10, 11], null))).toEqual([1, 2, 3]);
  });

  it('se limite aux comptes du budget quand il en couvre plusieurs', () => {
    expect(ids(cellTransactions(txns, [10], [1]))).toEqual([1]);
  });

  it('n\'attribue jamais une transaction sans catégorie', () => {
    expect(ids(cellTransactions(txns, [], null))).toEqual([]);
    expect(ids(cellTransactions(txns, [10, 11, 12], null))).not.toContain(4);
  });

  it('dans le plan, une dépense « imprévu » quitte son enveloppe pour la provision', () => {
    const marked = [
      { id: 6, category_id: 10, account_id: 1, is_debit: true, is_unplanned: true },     // marquée : à la provision
      { id: 7, category_id: 10, account_id: 1, is_debit: true, is_unplanned: false },    // « c'est normal »
      { id: 8, category_id: 11, account_id: 1, is_debit: false, is_unplanned: true },    // un revenu n'est jamais imprévu
      { id: 9, category_id: 13, account_id: 1, is_debit: true, is_unplanned: true },     // hors enveloppe, marquée
    ];
    expect(ids(cellTransactions(marked, [10, 11], null, 'exclude'))).toEqual([7, 8]);
    expect(ids(cellTransactions(marked, [], null, 'only'))).toEqual([6, 9]);
    expect(ids(cellTransactions(marked, [10], null))).toEqual([6, 7]);                 // le tableau de budget : inchangé
  });
});

describe('selectionAmounts — les montants de la cellule choisie, lus dans le tableau', () => {
  const months = ['2026-08', '2026-09', '2027-01'];
  const row = (id: number, cells: Partial<MergedCell>[], over: Partial<MergedRow> = {}): MergedRow => ({
    category_id: id, category_name: `cat ${id}`, category_color: '', is_investment: false,
    cells: cells.map((c, i) => cell({ month: months[i], ...c })), ...over,
  });
  const data: MergedBudget = {
    months,
    sections: [{
      section: 'depenses_variables', section_label: 'DÉPENSES VARIABLES',
      rows: [
        row(10, [{ actual_cents: 1000 }, { actual_cents: 2000, expected_cents: 500 }, { actual_cents: 300 }]),
        row(20, [{}, { actual_cents: 100 }, {}]),                                        // a parent…
        row(21, [{ actual_cents: 40 }, { planned_cents: 700, planned_state: 'planned', planned_active_cents: 700 }, {}], { parent_id: 20 }),   // …and its child
        row(30, [{ actual_cents: 9000 }, {}, {}], { is_investment: true }),
      ],
      section_totals: row(-1, [{ actual_cents: 10040 }, { actual_cents: 2100, expected_cents: 1200 }, { actual_cents: 300 }], { category_id: null }),
    }],
    reste_row: row(-2, [{}, {}, {}], { category_id: null }),
    grand_total_row: row(-3, [{}, {}, {}], { category_id: null }),
  };

  it('une catégorie sur un mois : réel, ajustement compris dans la valeur', () => {
    expect(selectionAmounts(data, { rowKey: 'cat:10', period: '2026-09' })).toEqual({ value_cents: 2500, actual_cents: 2000 });
  });

  it('une colonne Total : toute l\'année, et seulement elle', () => {
    expect(selectionAmounts(data, { rowKey: 'cat:10', period: '2026' })).toEqual({ value_cents: 3500, actual_cents: 3000 });
    expect(selectionAmounts(data, { rowKey: 'cat:10', period: '2027' })).toEqual({ value_cents: 300, actual_cents: 300 });
  });

  it('un groupe : le parent et ses sous-catégories, prévision active comprise', () => {
    expect(selectionAmounts(data, { rowKey: 'group:20', period: '2026-09' })).toEqual({ value_cents: 800, actual_cents: 100 });
  });

  it('un total de section, et le total hors investissements', () => {
    expect(selectionAmounts(data, { rowKey: 'total:depenses_variables', period: '2026-09' })).toEqual({ value_cents: 3300, actual_cents: 2100 });
    expect(selectionAmounts(data, { rowKey: 'total:hors-investissements', period: '2026-08' })).toEqual({ value_cents: 1040, actual_cents: 1040 });
  });

  it('rien si la ligne ou la période n\'est plus dans le tableau', () => {
    expect(selectionAmounts(data, { rowKey: 'cat:999', period: '2026-09' })).toBeNull();
    expect(selectionAmounts(data, { rowKey: 'cat:10', period: '2030-01' })).toBeNull();
  });
});

