// SSmartTec: loads the planner's wall-tablet script on every Home Assistant page (not only on dashboards), so a shared
// wall tablet's login stays on its own dashboard wherever it opens. Nothing happens in homes without the script.
if (!window.__sstWall) import('/local/ssmarttec/sst-wall.js?t=' + Math.floor(Date.now() / 3600000)).catch(() => {});
