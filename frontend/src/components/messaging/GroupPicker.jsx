import React, { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { Loader2, Users } from 'lucide-react';
import { Button } from '@/components/ui/button';
import { Checkbox } from '@/components/ui/checkbox';
import api from '../../utils/api';

// Pick one or more contact groups; each number is loaded once
const GroupPicker = ({ onLoadGroups }) => {
  const [groups, setGroups] = useState(null);
  const [selected, setSelected] = useState([]);
  const [loading, setLoading] = useState(false);

  useEffect(() => {
    api.get('/contacts/groups')
      .then(res => setGroups(res.data.groups || []))
      .catch(() => setGroups([]));
  }, []);

  const toggle = (id) => setSelected(s => (s.includes(id) ? s.filter(x => x !== id) : [...s, id]));
  const contactSum = (groups || []).filter(g => selected.includes(g.id)).reduce((n, g) => n + (g.contactCount || 0), 0);

  const handleLoad = async () => {
    setLoading(true);
    await onLoadGroups(selected);
    setLoading(false);
  };

  if (groups === null) return <Loader2 className="h-5 w-5 animate-spin mx-auto my-6 text-slate-400" />;
  if (groups.length === 0) {
    return (
      <div className="text-center py-6 text-sm text-slate-500" data-testid="group-picker-empty">
        <Users className="h-8 w-8 mx-auto mb-2 text-slate-300" />
        No groups yet. <Link to="/contacts" className="text-blue-600 underline">Create groups in Contacts</Link>
      </div>
    );
  }

  return (
    <div className="space-y-3" data-testid="group-picker">
      <div className="border rounded-lg divide-y max-h-56 overflow-y-auto">
        {groups.map(g => (
          <label key={g.id} className="flex items-center gap-3 px-3 py-2 cursor-pointer hover:bg-slate-50">
            <Checkbox
              checked={selected.includes(g.id)}
              onCheckedChange={() => toggle(g.id)}
              data-testid={`group-picker-checkbox-${g.id}`}
            />
            <span className="h-2.5 w-2.5 rounded-full shrink-0" style={{ backgroundColor: g.color }} />
            <span className="flex-1 text-sm font-medium text-slate-800">{g.name}</span>
            <span className="text-xs text-slate-500">{g.contactCount || 0} contacts</span>
          </label>
        ))}
      </div>
      <p className="text-xs text-slate-500">
        A number in more than one selected group gets the message only once. Your groups are not changed.
      </p>
      <Button
        type="button"
        className="w-full"
        disabled={selected.length === 0 || loading}
        onClick={handleLoad}
        data-testid="load-groups-btn"
      >
        {loading && <Loader2 className="h-4 w-4 mr-2 animate-spin" />}
        {selected.length === 0
          ? 'Select one or more groups'
          : `Load ${selected.length} group${selected.length > 1 ? 's' : ''} (up to ${contactSum} contacts)`}
      </Button>
    </div>
  );
};

export default GroupPicker;
