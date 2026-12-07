import React, { useMemo, useState } from 'react';
import { Download, Loader2 } from 'lucide-react';
import * as XLSX from 'xlsx';
import { toast } from 'sonner';

import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Label } from '@/components/ui/label';
import { Progress } from '@/components/ui/progress';
import {
  Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle,
} from '@/components/ui/dialog';
import api from '../../utils/api';
import { COUNTRY_OPTIONS, findColumns, normalizePhone, applyCountryColumn } from '../../utils/phoneValidator';

const CHUNK_SIZE = 1000;
export const SAMPLE_HEADERS = ['Name', 'Phone', 'Country Code', 'Company Name', 'Email', 'DOB', 'Anniversary'];
const SAMPLE_ROWS = [
  ['Ravi Kumar', '9876543210', '91', 'Sharma Traders', 'ravi@example.com', '1990-05-14', '2015-11-20'],
  ['Ahmed Ali', '501234567', '971', 'Ali Electronics', '', '', ''],
  ['John Smith', '+447911123456', '', 'Smith & Co', '', '', ''],
];

const downloadSample = () => {
  const sheet = XLSX.utils.aoa_to_sheet([SAMPLE_HEADERS, ...SAMPLE_ROWS]);
  sheet['!cols'] = SAMPLE_HEADERS.map(() => ({ wch: 18 }));
  const book = XLSX.utils.book_new();
  XLSX.utils.book_append_sheet(book, sheet, 'Contacts');
  XLSX.writeFile(book, 'contacts_sample.xlsx');
};
const NEW_GROUP = '__new__';

// Same number written differently (+91 98765…, 098765…, 98765…) counts once; last row wins
const dedupeRows = (rows, dial) => {
  const iso = COUNTRY_OPTIONS.find(c => c.dial === dial)?.iso || 'IN';
  const byNumber = new Map();
  rows.forEach(r => {
    const key = normalizePhone(applyCountryColumn(r.phone, r.countryCode), iso) || r.phone.replace(/\D/g, '');
    const filled = Object.fromEntries(Object.entries(r).filter(([, v]) => v !== '' && v !== undefined));
    byNumber.set(key, byNumber.has(key) ? { ...byNumber.get(key), ...filled } : r);
  });
  return { uniqueRows: [...byNumber.values()], duplicateCount: rows.length - byNumber.size };
};

const readRows = async (file) => {
  const workbook = XLSX.read(await file.arrayBuffer());
  const rows = XLSX.utils.sheet_to_json(workbook.Sheets[workbook.SheetNames[0]], { raw: false, defval: '' });
  if (!rows.length) return { rows: [], codeCol: null };
  const { phoneCol, nameCol, codeCol, companyCol } = findColumns(Object.keys(rows[0]));
  if (!phoneCol) throw new Error('Could not find a phone column');
  const pick = (row, ...keys) => String(keys.map(k => row[k]).find(v => v !== undefined && v !== '') ?? '').trim();
  return {
    codeCol,
    rows: rows.map(row => ({
      name: nameCol ? String(row[nameCol] ?? '').trim() : '',
      company: companyCol ? String(row[companyCol] ?? '').trim() : '',
      phone: String(row[phoneCol] ?? '').trim(),
      countryCode: codeCol ? String(row[codeCol] ?? '').trim() || undefined : undefined,
      email: pick(row, 'Email', 'email'),
      dob: pick(row, 'DOB', 'dob', 'Birthday', 'Date of Birth'),
      anniversary: pick(row, 'Anniversary', 'anniversary'),
      sendBirthdayWish: true,
      sendAnniversaryWish: true,
    })).filter(r => r.phone),
  };
};

// Excel/CSV import into a chosen group, uploaded in chunks
const ImportContactsDialog = ({ open, onOpenChange, groups, defaultDial = '91', initialGroupId = '', onDone }) => {
  const [rows, setRows] = useState([]);
  const [codeCol, setCodeCol] = useState(null);
  const [groupId, setGroupId] = useState(initialGroupId);
  const [newGroupName, setNewGroupName] = useState('');
  const [dial, setDial] = useState(defaultDial);
  const [progress, setProgress] = useState(null);
  const { uniqueRows, duplicateCount } = useMemo(() => dedupeRows(rows, dial), [rows, dial]);
  const previewIso = COUNTRY_OPTIONS.find(c => c.dial === dial)?.iso || 'IN';

  React.useEffect(() => { if (open) setGroupId(initialGroupId); }, [open, initialGroupId]);

  const reset = () => { setRows([]); setCodeCol(null); setNewGroupName(''); setProgress(null); };
  const close = () => { reset(); onOpenChange(false); };

  const handleFile = async (e) => {
    const file = e.target.files?.[0];
    if (!file) return;
    try {
      const parsed = await readRows(file);
      setRows(parsed.rows);
      setCodeCol(parsed.codeCol);
      const dupes = dedupeRows(parsed.rows, dial).duplicateCount;
      toast.success(`Found ${parsed.rows.length - dupes} numbers` + (dupes ? ` — ${dupes} duplicate(s) removed` : ''));
    } catch (err) {
      toast.error(err.message || 'Failed to read file');
    }
  };

  const resolveGroupId = async () => {
    if (groupId !== NEW_GROUP) return groupId || null;
    const res = await api.post('/contacts/groups', { name: newGroupName.trim() });
    return res.data.group.id;
  };

  const handleImport = async () => {
    if (groupId === NEW_GROUP && !newGroupName.trim()) { toast.error('Enter a name for the new group'); return; }
    try {
      const targetGroup = await resolveGroupId();
      const totals = { imported: 0, addedToGroup: 0, updated: 0, skipped: 0, invalid: 0, duplicatesInFile: 0 };
      setProgress(0);
      for (let i = 0; i < uniqueRows.length; i += CHUNK_SIZE) {
        const res = await api.post('/contacts/bulk-import', {
          contacts: uniqueRows.slice(i, i + CHUNK_SIZE),
          defaultCountryCode: `+${dial}`,
          groupIds: targetGroup ? [targetGroup] : [],
        });
        Object.keys(totals).forEach(k => { totals[k] += res.data[k] || 0; });
        setProgress(Math.round(Math.min(i + CHUNK_SIZE, uniqueRows.length) / uniqueRows.length * 100));
      }
      const parts = [`${totals.imported} new`];
      if (targetGroup) parts.push(`${totals.addedToGroup} existing added to group`);
      if (totals.updated) parts.push(`${totals.updated} name/company updated`);
      if (totals.skipped) parts.push(`${totals.skipped} already there`);
      if (totals.invalid) parts.push(`${totals.invalid} invalid skipped`);
      toast.success(`Import done: ${parts.join(', ')}`);
      close();
      onDone();
    } catch (err) {
      toast.error(err.response?.data?.detail || 'Import failed');
      setProgress(null);
    }
  };

  const busy = progress !== null;
  return (
    <Dialog open={open} onOpenChange={(v) => (v ? onOpenChange(true) : close())}>
      <DialogContent className="max-w-lg">
        <DialogHeader>
          <DialogTitle>Import Contacts</DialogTitle>
          <DialogDescription>
            Excel/CSV with a Phone column. If a number is already saved, its name and company are updated from the new file.
          </DialogDescription>
        </DialogHeader>
        <div className="space-y-4">
          <div className="rounded-lg border bg-slate-50 p-3 space-y-2" data-testid="import-sample-headers">
            <p className="text-xs font-medium text-slate-700">Column headers (only Phone is required):</p>
            <div className="flex flex-wrap gap-1.5">
              {SAMPLE_HEADERS.map(h => (
                <span key={h} className={`text-xs px-2 py-0.5 rounded border bg-white ${h === 'Phone' ? 'border-emerald-500 text-emerald-700 font-medium' : 'text-slate-600'}`}>{h}</span>
              ))}
            </div>
            <p className="text-xs text-slate-500">DOB / Anniversary as YYYY-MM-DD. Leave Country Code empty if the phone already has it.</p>
            <Button type="button" variant="outline" size="sm" onClick={downloadSample} data-testid="download-sample-btn">
              <Download className="w-4 h-4 mr-1" /> Download sample Excel
            </Button>
          </div>
          <div className="space-y-1.5">
            <Label>Add to group</Label>
            <select
              value={groupId}
              onChange={(e) => setGroupId(e.target.value)}
              className="w-full h-10 rounded-md border border-slate-200 bg-white px-3 text-sm"
              data-testid="import-group-select"
            >
              <option value="">No group</option>
              {groups.map(g => <option key={g.id} value={g.id}>{g.name}</option>)}
              <option value={NEW_GROUP}>+ Create new group…</option>
            </select>
            {groupId === NEW_GROUP && (
              <Input
                placeholder="New group name"
                value={newGroupName}
                onChange={(e) => setNewGroupName(e.target.value)}
                data-testid="import-new-group-name"
              />
            )}
          </div>
          <div className="space-y-1.5">
            <Label>Country for numbers without a code</Label>
            <select
              value={dial}
              onChange={(e) => setDial(e.target.value)}
              className="w-full h-10 rounded-md border border-slate-200 bg-white px-3 text-sm"
              data-testid="import-country-select"
            >
              {COUNTRY_OPTIONS.map(c => <option key={c.iso} value={c.dial}>{c.name} (+{c.dial})</option>)}
            </select>
            <p className="text-xs text-slate-500">
              Numbers that already have a country code (+971…, 00971…, 971…) keep it.
              {codeCol ? ` Using the "${codeCol}" column where it is filled.` : ''}
            </p>
          </div>
          <Input type="file" accept=".xlsx,.xls,.csv" onChange={handleFile} disabled={busy} data-testid="import-file-input" />
          {rows.length > 0 && (
            <div className="border rounded-lg p-3 max-h-40 overflow-y-auto" data-testid="import-preview">
              <p className="text-sm font-medium mb-1">{uniqueRows.length} numbers ready to import</p>
              {duplicateCount > 0 && (
                <p className="text-xs text-amber-700 mb-2" data-testid="import-duplicates-removed">
                  {duplicateCount} duplicate number{duplicateCount > 1 ? 's' : ''} in the file removed (the last row's details are kept)
                </p>
              )}
              {uniqueRows.slice(0, 5).map((c, i) => (
                <p key={i} className="text-xs text-slate-600">
                  {c.name || '(no name)'}{c.company ? ` (${c.company})` : ''} — {normalizePhone(applyCountryColumn(c.phone, c.countryCode), previewIso) || `${c.phone} (invalid)`}
                </p>
              ))}
              {uniqueRows.length > 5 && <p className="text-xs text-slate-400">…and {uniqueRows.length - 5} more</p>}
            </div>
          )}
          {busy && <Progress value={progress} data-testid="import-progress" />}
        </div>
        <DialogFooter>
          <Button type="button" variant="outline" onClick={close} disabled={busy}>Cancel</Button>
          <Button onClick={handleImport} disabled={!rows.length || busy} data-testid="import-submit-btn">
            {busy && <Loader2 className="w-4 h-4 mr-2 animate-spin" />}
            Import {uniqueRows.length} Contacts
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
};

export default ImportContactsDialog;
