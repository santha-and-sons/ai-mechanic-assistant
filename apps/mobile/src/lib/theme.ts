// The web app's look: dark chrome, white canvas, one blue, square corners.
export const c = {
  chrome: '#1f1f1f',
  nav: '#2d2d30',
  canvas: '#ffffff',
  paper: '#fafafa',
  text: '#262626',
  muted: '#737373',
  line: '#d4d4d4',
  lineSoft: '#ececec',
  blue: '#0072c6',
  blueHover: '#005a9e',
  rowHover: '#e5f1fb',
  rowOn: '#cce4f7',
  warn: '#9a6700',
  warnBg: '#fff8e1',
  err: '#c50f1f',
  ok: '#107c10',
  okBg: '#dff6dd',
};

export const t = {
  caps: { fontSize: 11, letterSpacing: 0.9, textTransform: 'uppercase' as const, color: c.muted },
  h1: { fontSize: 30, fontWeight: '300' as const, color: c.text, textTransform: 'lowercase' as const },
  body: { fontSize: 15, lineHeight: 22, color: c.text },
  small: { fontSize: 12, color: c.muted },
};
