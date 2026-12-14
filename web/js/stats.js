/* web/js/stats.js – kleine Hilfsfunktionen für die Statistikansicht.
   Die eigentliche Darstellung liegt in app.js; hier werden nur Zahlen
   konsistent formatiert und Tooltips gesetzt. */

window.StatsFormat = {
  number(value) {
    const n = Number(value || 0);
    return Number.isInteger(n) ? n.toLocaleString('de-DE') : n.toLocaleString('de-DE', { maximumFractionDigits: 2 });
  },
  percent(value) {
    return `${window.StatsFormat.number(value)} %`;
  },
};

document.addEventListener('DOMContentLoaded', () => {
  document.querySelectorAll('.stat-list span').forEach((el) => {
    el.title = el.textContent.replaceAll('_', ' ');
  });
});
