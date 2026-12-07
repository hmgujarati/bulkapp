import { parsePhoneNumberFromString, getCountries, getCountryCallingCode } from 'libphonenumber-js';

const regionNames = typeof Intl !== 'undefined' && Intl.DisplayNames
  ? new Intl.DisplayNames(['en'], { type: 'region' })
  : null;

const PRIORITY = ['IN', 'AE', 'US', 'GB', 'SA', 'SG', 'AU', 'CA'];

export const COUNTRY_OPTIONS = (() => {
  const all = getCountries().map((iso) => ({
    iso,
    dial: getCountryCallingCode(iso),
    name: regionNames?.of(iso) || iso,
  }));
  all.sort((a, b) => a.name.localeCompare(b.name));
  const priority = PRIORITY.map((iso) => all.find((c) => c.iso === iso)).filter(Boolean);
  const rest = all.filter((c) => !PRIORITY.includes(c.iso));
  return [...priority, ...rest];
})();

export const dialCodeFor = (iso) => {
  const found = COUNTRY_OPTIONS.find((c) => c.iso === iso);
  return found ? found.dial : '';
};

/**
 * Returns the number in E.164 (with +) or null when it can't be a real number.
 * Tries the raw digits as an international number first, then as a national
 * number of the selected country (so 10-digit Indian numbers get +91).
 */
export const normalizePhone = (raw, countryIso = 'IN') => {
  // 00 is the international access prefix — it means "+"
  const cleaned = String(raw ?? '').replace(/[^\d+]/g, '').replace(/^00/, '+');
  if (!cleaned || cleaned === '+') return null;

  // A local number of the selected country wins over a coincidental
  // international match (e.g. 5012345678 in AE is not Belize).
  if (!cleaned.startsWith('+')) {
    const national = parsePhoneNumberFromString(cleaned.replace(/^0+/, ''), countryIso);
    if (national?.isValid() && national.country === countryIso) return national.number;
  }

  const withPlus = cleaned.startsWith('+') ? cleaned : `+${cleaned}`;
  const asInternational = parsePhoneNumberFromString(withPlus);
  if (asInternational?.isValid()) return asInternational.number;

  return null;
};

/**
 * Normalizes a recipient list, dropping numbers that can never be delivered.
 * Phones are kept in E.164 with "+" so a number's own country code never changes;
 * `raw` keeps the original text so "Re-check" can re-apply a different country.
 */
export const processRecipients = (list, countryIso = 'IN') => {
  const valid = [];
  const invalid = [];
  const seen = new Set(); // same number twice -> sent once
  let duplicates = 0;
  list.forEach((r) => {
    const source = r.raw ?? r.phone;
    const phone = normalizePhone(source, countryIso);
    if (phone) {
      if (seen.has(phone)) duplicates += 1;
      else {
        seen.add(phone);
        valid.push({ ...r, phone, raw: source });
      }
    } else if (String(source ?? '').trim()) invalid.push(String(source).trim());
  });
  return { valid, invalid, duplicates };
};

const CODE_COLUMN = /(country|dial|isd|calling).*code|^\s*(code|cc|isd)\s*$/i;

/** Finds phone / name / optional country-code columns in an Excel header row. */
export const findColumns = (columns) => {
  const codeCol = columns.find((c) => CODE_COLUMN.test(c));
  const rest = columns.filter((c) => c !== codeCol);
  const phoneCol = [/phone/i, /mobile/i, /whats\s*app/i, /number|contact/i]
    .map((re) => rest.find((c) => re.test(c)))
    .find(Boolean);
  const companyCol = rest.find((c) => c !== phoneCol && /company|business|firm|organi[sz]ation/i.test(c));
  const nameCol = rest.find((c) => c !== phoneCol && c !== companyCol && /name/i.test(c));
  return { phoneCol, nameCol, codeCol, companyCol };
};

/**
 * Combines a phone with its row's country-code column. Numbers already written
 * with + / 00, or already starting with that code, are left as they are.
 */
export const applyCountryColumn = (phone, code) => {
  const raw = String(phone ?? '').trim();
  const cc = String(code ?? '').replace(/\D/g, '');
  if (!cc || raw.startsWith('+') || raw.replace(/\D/g, '').startsWith('00')) return raw;
  const digits = raw.replace(/\D/g, '').replace(/^0+/, '');
  if (digits.startsWith(cc)) {
    const own = parsePhoneNumberFromString(`+${digits}`);
    if (own?.isValid() && own.countryCallingCode === cc) return own.number;
  }
  return `+${cc}${digits}`;
};
