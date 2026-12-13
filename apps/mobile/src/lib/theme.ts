// An iPhone look: white and grouped-grey backgrounds, the system blue, rounded corners, sentence-case labels.
export const c = {
  chrome: '#1c1c1e',   // the sign-in screen and the number plate's ink
  canvas: '#ffffff',
  group: '#f2f2f7',    // behind grouped lists (Vehicles, Upload, More)
  fill: '#f2f2f7',     // fields, chips and cards on white
  paper: '#f9f9fb',
  text: '#000000',
  text2: '#3c3c43',
  muted: '#8e8e93',
  line: '#c6c6c8',
  lineSoft: '#e5e5ea',
  blue: '#007aff',
  blueHover: '#0062cc',
  blueSoft: '#e8f1ff',
  rowHover: '#e5e5ea',
  rowOn: '#e8f1ff',
  warn: '#9a5b00',
  warnBg: '#fff5e0',
  err: '#d70015',
  ok: '#248a3d',
  okBg: '#e6f6ea',
};

export const t = {
  caps: { fontSize: 13, lineHeight: 18, color: c.muted },   // section labels and small captions
  h1: { fontSize: 34, lineHeight: 41, fontWeight: '700' as const, color: c.text },
  title: { fontSize: 17, lineHeight: 22, fontWeight: '600' as const, color: c.text },
  body: { fontSize: 16, lineHeight: 22, color: c.text },
  small: { fontSize: 13, lineHeight: 18, color: c.muted },
};
