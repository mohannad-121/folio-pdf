/**
 * Site-wide constants and the few interface words the prerendered static HTML needs
 * (section headings, nav). Page copy itself comes from seo/content/<lang>/*.json.
 */

export const BRAND = 'AM PDF Editor'
export const DEFAULT_SITE_URL = 'https://pdf.nextauraos.tech'

export const LANGS = ['en', 'ar', 'es', 'fr', 'de', 'pt']
export const RTL = new Set(['ar'])

/** Open Graph locale per interface language. */
export const OG_LOCALE = { en: 'en_US', ar: 'ar_AR', es: 'es_ES', fr: 'fr_FR', de: 'de_DE', pt: 'pt_BR' }

export const LANG_NAMES = { en: 'English', ar: 'العربية', es: 'Español', fr: 'Français', de: 'Deutsch', pt: 'Português' }

/** Static-HTML labels. Missing keys fall back to English. */
export const UI = {
  en: {
    home: 'Home',
    allTools: 'All PDF tools',
    pricing: 'Pricing',
    howTo: 'How to use {name}',
    features: 'Features',
    faq: 'Frequently asked questions',
    related: 'Related tools',
    categories: 'Tool categories',
    languages: 'Languages',
    toolsIn: 'Tools in {name}',
    open: 'Open {name}',
    noscript: 'AM PDF Editor runs in your browser and needs JavaScript. Enable it to use this tool.',
    footer: 'Every PDF tool in one place. Files are deleted automatically after 24 hours.',
    breadcrumb: 'Breadcrumb',
    primary: 'Main',
  },
  ar: {
    home: 'الرئيسية',
    allTools: 'كل أدوات PDF',
    pricing: 'الأسعار',
    howTo: 'كيفية استخدام {name}',
    features: 'المزايا',
    faq: 'الأسئلة الشائعة',
    related: 'أدوات ذات صلة',
    categories: 'فئات الأدوات',
    languages: 'اللغات',
    toolsIn: 'أدوات {name}',
    open: 'افتح {name}',
    noscript: 'يعمل AM PDF Editor في متصفحك ويحتاج إلى JavaScript. فعّله لاستخدام هذه الأداة.',
    footer: 'كل أدوات PDF في مكان واحد. تُحذف الملفات تلقائيًا بعد 24 ساعة.',
    breadcrumb: 'مسار التنقل',
    primary: 'التنقل الرئيسي',
  },
  es: {
    home: 'Inicio',
    allTools: 'Todas las herramientas PDF',
    pricing: 'Precios',
    howTo: 'Cómo usar {name}',
    features: 'Características',
    faq: 'Preguntas frecuentes',
    related: 'Herramientas relacionadas',
    categories: 'Categorías de herramientas',
    languages: 'Idiomas',
    toolsIn: 'Herramientas de {name}',
    open: 'Abrir {name}',
    noscript: 'AM PDF Editor funciona en tu navegador y necesita JavaScript. Actívalo para usar esta herramienta.',
    footer: 'Todas las herramientas PDF en un solo lugar. Los archivos se eliminan automáticamente a las 24 horas.',
    breadcrumb: 'Ruta de navegación',
    primary: 'Principal',
  },
  fr: {
    home: 'Accueil',
    allTools: 'Tous les outils PDF',
    pricing: 'Tarifs',
    howTo: 'Comment utiliser {name}',
    features: 'Fonctionnalités',
    faq: 'Questions fréquentes',
    related: 'Outils associés',
    categories: "Catégories d'outils",
    languages: 'Langues',
    toolsIn: 'Outils : {name}',
    open: 'Ouvrir {name}',
    noscript: 'AM PDF Editor fonctionne dans votre navigateur et nécessite JavaScript. Activez-le pour utiliser cet outil.',
    footer: 'Tous les outils PDF au même endroit. Les fichiers sont supprimés automatiquement après 24 heures.',
    breadcrumb: "Fil d'Ariane",
    primary: 'Principal',
  },
  de: {
    home: 'Startseite',
    allTools: 'Alle PDF-Tools',
    pricing: 'Preise',
    howTo: 'So verwenden Sie {name}',
    features: 'Funktionen',
    faq: 'Häufige Fragen',
    related: 'Ähnliche Tools',
    categories: 'Tool-Kategorien',
    languages: 'Sprachen',
    toolsIn: 'Tools: {name}',
    open: '{name} öffnen',
    noscript: 'AM PDF Editor läuft im Browser und benötigt JavaScript. Aktivieren Sie es, um dieses Tool zu nutzen.',
    footer: 'Alle PDF-Tools an einem Ort. Dateien werden nach 24 Stunden automatisch gelöscht.',
    breadcrumb: 'Brotkrumennavigation',
    primary: 'Hauptnavigation',
  },
  pt: {
    home: 'Início',
    allTools: 'Todas as ferramentas PDF',
    pricing: 'Preços',
    howTo: 'Como usar {name}',
    features: 'Recursos',
    faq: 'Perguntas frequentes',
    related: 'Ferramentas relacionadas',
    categories: 'Categorias de ferramentas',
    languages: 'Idiomas',
    toolsIn: 'Ferramentas de {name}',
    open: 'Abrir {name}',
    noscript: 'O AM PDF Editor funciona no navegador e precisa de JavaScript. Ative-o para usar esta ferramenta.',
    footer: 'Todas as ferramentas PDF em um só lugar. Os arquivos são excluídos automaticamente após 24 horas.',
    breadcrumb: 'Trilha de navegação',
    primary: 'Principal',
  },
}

export function ui(lang, key, vars) {
  const s = UI[lang]?.[key] ?? UI.en[key] ?? key
  return vars ? s.replace(/\{(\w+)\}/g, (m, k) => (k in vars ? String(vars[k]) : m)) : s
}
