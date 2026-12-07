import { useState, useCallback } from 'react';
import { toast } from 'sonner';
import * as XLSX from 'xlsx';
import { processRecipients, findColumns, applyCountryColumn } from '../utils/phoneValidator';
import api from '../utils/api';

export const useRecipients = () => {
  const [recipients, setRecipients] = useState([]);
  const [country, setCountry] = useState('IN');
  const [invalidNumbers, setInvalidNumbers] = useState([]);

  // Normalize + drop numbers that can never be delivered
  const applyList = useCallback((list, countryIso) => {
    const { valid, invalid, duplicates } = processRecipients(list, countryIso);
    setRecipients(valid);
    setInvalidNumbers(invalid);

    const notes = [];
    if (invalid.length > 0) notes.push(`${invalid.length} invalid number(s) removed`);
    if (duplicates > 0) notes.push(`${duplicates} duplicate(s) removed`);
    toast.success(`Loaded ${valid.length} recipients${notes.length ? ` — ${notes.join(', ')}` : ''}`);
    return valid;
  }, []);

  // Parse Excel file
  const parseExcelFile = useCallback(async (file, countryIso = country) => {
    if (!file) return;

    try {
      const data = await file.arrayBuffer();
      const workbook = XLSX.read(data);
      const worksheet = workbook.Sheets[workbook.SheetNames[0]];
      const jsonData = XLSX.utils.sheet_to_json(worksheet, { defval: '' }); // keep blank cells so every column is detected

      if (jsonData.length === 0) {
        toast.error('Excel file is empty');
        return;
      }

      const { phoneCol, nameCol, codeCol } = findColumns(Object.keys(jsonData[0]));

      if (!phoneCol) {
        toast.error('Could not find phone column');
        return;
      }

      const rows = jsonData.map(row => ({
        phone: applyCountryColumn(row[phoneCol], codeCol ? row[codeCol] : ''),
        name: row[nameCol] ? String(row[nameCol]).trim() : ''
      })).filter(r => r.phone);

      applyList(rows, countryIso);
    } catch (error) {
      toast.error('Failed to parse Excel file');
    }
  }, [applyList, country]);

  // Parse text input (one number per line, optional ", name")
  const parseTextInput = useCallback((text, countryIso = country) => {
    const rows = text.split('\n').filter(line => line.trim()).map(line => {
      const parts = line.split(',').map(p => p.trim());
      return { phone: parts[0] || '', name: parts[1] || '' };
    }).filter(r => r.phone);

    applyList(rows, countryIso);
  }, [applyList, country]);

  // Re-apply country code / validation to the current list (e.g. after changing country)
  const reapplyCountry = useCallback((countryIso) => {
    if (recipients.length === 0) {
      toast.error('Add some numbers first');
      return;
    }
    const { valid, invalid } = processRecipients(recipients, countryIso);
    setRecipients(valid);
    setInvalidNumbers(invalid);
    toast.success(
      invalid.length > 0
        ? `${valid.length} numbers fixed for the selected country. Removed ${invalid.length} invalid.`
        : `All ${valid.length} numbers are valid for the selected country`
    );
  }, [recipients]);

  // Load numbers from saved contact groups (backend already sends each number once)
  const loadFromGroups = useCallback(async (groupIds) => {
    try {
      const res = await api.post('/contacts/groups/recipients', { groupIds });
      const { recipients: list, duplicatesRemoved, groupCount } = res.data;
      const { valid, invalid } = processRecipients(list, country);
      setRecipients(valid);
      setInvalidNumbers(invalid);
      toast.success(
        `Loaded ${valid.length} contacts from ${groupCount} group(s)` +
        (duplicatesRemoved ? ` — ${duplicatesRemoved} duplicate number(s) removed` : '')
      );
      return res.data;
    } catch (error) {
      toast.error(error.response?.data?.detail || 'Failed to load groups');
      return null;
    }
  }, [country]);

  // Remove duplicates
  const removeDuplicates = useCallback(() => {
    const seen = new Set();
    const unique = recipients.filter(r => {
      const phone = r.phone.replace(/\D/g, '');
      if (seen.has(phone)) return false;
      seen.add(phone);
      return true;
    });

    const removed = recipients.length - unique.length;
    setRecipients(unique);
    toast.success(`Removed ${removed} duplicate(s). ${unique.length} unique recipients.`);
  }, [recipients]);

  const removeRecipient = useCallback((index) => {
    setRecipients(prev => prev.filter((_, i) => i !== index));
  }, []);

  const clearRecipients = useCallback(() => {
    setRecipients([]);
    setInvalidNumbers([]);
  }, []);

  return {
    recipients,
    setRecipients,
    country,
    setCountry,
    invalidNumbers,
    parseExcelFile,
    parseTextInput,
    loadFromGroups,
    reapplyCountry,
    removeDuplicates,
    removeRecipient,
    clearRecipients
  };
};

export default useRecipients;
