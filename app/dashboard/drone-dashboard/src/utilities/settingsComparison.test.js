import { compareSettings, importedSnapshot, settingsSnapshot } from './settingsComparison';

const fields = [
  { name:'A', title:'Amount', value_type:'integer', unit:'m' },
  { name:'B', title:'Option', value_type:'boolean' },
  { name:'S', secret:true }, { name:'OLD', deprecated:true },
];
const file = entries => JSON.stringify({kind:'mds-env-profile', version:1, scope:'node', entries});

test('compares typed profiles, hides secrets and unknown values, and distinguishes missing from unsupported', () => {
  const a = importedSnapshot(file({ A:'01', B:true, OLD:3, X:'private unknown', S:'secret value' }), 'node', fields);
  const b = importedSnapshot(file({ A:1 }), 'node', fields);
  const rows = compareSettings(a.snapshot,b.snapshot);
  expect(rows.map(r => [r.name,r.status])).toEqual([['B','Missing'],['OLD','Unsupported'],['X','Unknown'],['A','Same']]);
  expect(JSON.stringify(rows)).not.toMatch(/private unknown|secret value/);
});
test('mismatched type or units are incompatible, an explicit value differs from inheritance, and either secret hides both', () => {
  const left = settingsSnapshot(fields,{A:{value_present:true,value:4,unit:'m'},B:{value_present:true,value:'true'}});
  const right = settingsSnapshot(fields,{A:{value_present:true,value:4,unit:'ft'},B:{value_present:false,default:true}});
  expect(compareSettings(left,right).map(r => r.status)).toEqual(['Incompatible','Changed']);
  expect(compareSettings(left, settingsSnapshot(fields,{A:{secret:true}})).some(r => r.name === 'A')).toBe(false);
});
