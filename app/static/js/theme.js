// Thème choisi, appliqué avant l'affichage (évite un flash clair / sombre). Fichier séparé :
// la politique de sécurité du contenu (CSP) interdit les scripts écrits dans la page.
try { const t = localStorage.getItem('wolw-theme'); if (t) document.documentElement.dataset.theme = t; } catch (e) { /* stockage indisponible */ }
