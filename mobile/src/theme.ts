// Palette taken from the subject: pond water, reed, silt. Alarm red is reserved for critical state only.
export const colors = {
  silt: '#EDF0E8',
  card: '#FFFFFF',
  ink: '#14262B',
  inkSoft: '#4B6064',
  pond: '#0E4B4F',
  pondLight: '#CFE3E1',
  reed: '#6F9A78',
  amber: '#C98A1B',
  alarm: '#B33A2A',
  line: '#D3DBD0',
};

export const space = { xs: 4, sm: 8, md: 16, lg: 24 };

export const healthColor = (h: string): string =>
  h === 'critical' ? colors.alarm : h === 'warning' ? colors.amber : h === 'ok' ? colors.reed : colors.inkSoft;

export const healthLabel = (h: string): string =>
  h === 'critical' ? 'Critical' : h === 'warning' ? 'Needs a look' : h === 'ok' ? 'Normal' : 'No data yet';
