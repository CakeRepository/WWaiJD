// Loaded on every page: sharing the site, the reading-mode dock, and small page helpers.

// Footer share button
document.addEventListener('DOMContentLoaded', function () {
    document.querySelectorAll('[data-share-site]').forEach((shareBtn) => {
        shareBtn.addEventListener('click', async () => {
            const shareUrl = 'https://wwaijd.org/';
            const shareData = {
                title: 'Athelstan',
                text: 'Ask Athelstan for clear, scripture-grounded Bible answers.',
                url: shareUrl
            };
            const originalLabel = shareBtn.textContent;

            const copyLink = async () => {
                if (navigator.clipboard && navigator.clipboard.writeText) {
                    await navigator.clipboard.writeText(shareUrl);
                    return;
                }
                const ta = document.createElement('textarea');
                ta.value = shareUrl;
                ta.setAttribute('readonly', '');
                ta.style.position = 'fixed';
                ta.style.left = '-9999px';
                document.body.appendChild(ta);
                ta.select();
                document.execCommand('copy');
                document.body.removeChild(ta);
            };

            try {
                if (navigator.share) {
                    await navigator.share(shareData);
                    shareBtn.textContent = 'Thanks!';
                    shareBtn.classList.add('is-shared');
                } else {
                    await copyLink();
                    shareBtn.textContent = 'Link copied!';
                    shareBtn.classList.add('is-copied');
                }
            } catch (err) {
                if (err && err.name === 'AbortError') return;
                try {
                    await copyLink();
                    shareBtn.textContent = 'Link copied!';
                    shareBtn.classList.add('is-copied');
                } catch (copyErr) {
                    shareBtn.textContent = 'Could not share';
                }
            }

            setTimeout(() => {
                shareBtn.textContent = originalLabel;
                shareBtn.classList.remove('is-copied', 'is-shared');
            }, 2000);
        });
    });
});

document.addEventListener('DOMContentLoaded', function () {
    // Paperwhite Theme Switcher + lower-left ambient dock
    function ensureAmbientDock() {
        let dock = document.getElementById('uiAmbientDock');
        if (dock) return dock;

        dock = document.createElement('div');
        dock.id = 'uiAmbientDock';
        dock.className = 'ui-ambient-dock';
        dock.setAttribute('role', 'toolbar');
        dock.setAttribute('aria-label', 'Display and sound controls');
        dock.innerHTML = `
            <button type="button" id="ambientSoundBtn" class="ui-ambient-dock-btn ui-ambient-sound-btn" title="Mute ambient sound" aria-pressed="false" aria-label="Mute ambient sound">
                <svg class="sound-icon-on" viewBox="0 0 24 24" aria-hidden="true">
                    <path d="M11 5L6 9H3v6h3l5 4V5z"/>
                    <path d="M15.5 8.5a5 5 0 0 1 0 7"/>
                    <path d="M18 6a8 8 0 0 1 0 12"/>
                </svg>
                <svg class="sound-icon-off" viewBox="0 0 24 24" aria-hidden="true">
                    <path d="M11 5L6 9H3v6h3l5 4V5z"/>
                    <path d="M22 9l-6 6M16 9l6 6"/>
                </svg>
            </button>
            <button type="button" id="ambientBookBtn" class="ui-ambient-dock-btn ui-ambient-book-btn" title="Switch to Paperwhite reading mode" aria-pressed="false" aria-label="Switch to Paperwhite reading mode">
                <span class="book-3d" aria-hidden="true">
                    <span class="book-back"></span>
                    <span class="book-pages"></span>
                    <span class="book-front"></span>
                    <span class="book-spine"></span>
                </span>
            </button>
        `;
        document.body.appendChild(dock);

        const soundBtn = document.getElementById('ambientSoundBtn');
        const bookBtn = document.getElementById('ambientBookBtn');

        // Sound mute only matters when the dynamic hope experience is present
        if (!document.getElementById('hopeCanvas') && soundBtn) {
            soundBtn.hidden = true;
        }

        if (soundBtn) {
            soundBtn.addEventListener('click', () => {
                const muted = !window.isAmbientSoundMuted();
                localStorage.setItem('wwaijd_ambient_sound', muted ? 'muted' : 'on');
                updateAmbientSoundButton(muted);
            });
        }

        if (bookBtn) {
            bookBtn.addEventListener('click', () => window.toggleTheme());
        }

        return dock;
    }

    function updateAmbientSoundButton(muted) {
        const btn = document.getElementById('ambientSoundBtn');
        if (!btn) return;
        btn.classList.toggle('is-muted', muted);
        btn.setAttribute('aria-pressed', muted ? 'true' : 'false');
        btn.title = muted ? 'Unmute ambient sound' : 'Mute ambient sound';
        btn.setAttribute('aria-label', muted ? 'Unmute ambient sound' : 'Mute ambient sound');
    }

    window.isAmbientSoundMuted = function () {
        return localStorage.getItem('wwaijd_ambient_sound') !== 'on'; // Silent until someone turns it on
    };

    function updateThemeToggleButton(isPaperwhite, animate) {
        const bookBtn = document.getElementById('ambientBookBtn');
        if (!bookBtn) return;

        if (animate) {
            bookBtn.classList.add('is-animating');
            // Force reflow so opening/closing always plays
            void bookBtn.offsetWidth;
        }

        bookBtn.classList.toggle('is-open', isPaperwhite);
        bookBtn.setAttribute('aria-pressed', isPaperwhite ? 'true' : 'false');

        if (isPaperwhite) {
            bookBtn.title = 'Switch to Dynamic UI';
            bookBtn.setAttribute('aria-label', 'Switch to Dynamic UI (close book)');
        } else {
            bookBtn.title = 'Switch to Paperwhite reading mode';
            bookBtn.setAttribute('aria-label', 'Switch to Paperwhite reading mode (open book)');
        }

        if (animate) {
            window.setTimeout(() => bookBtn.classList.remove('is-animating'), 800);
        }
    }

    function initPaperwhiteTheme() {
        ensureAmbientDock();
        const savedTheme = localStorage.getItem('wwaijd_theme');
        const isPaperwhite = savedTheme === 'paperwhite';
        if (isPaperwhite) {
            document.body.classList.add('paperwhite-mode');
        }
        updateThemeToggleButton(isPaperwhite, false);
        updateAmbientSoundButton(window.isAmbientSoundMuted());
    }

    window.toggleTheme = function () {
        const bookBtn = document.getElementById('ambientBookBtn');
        const willBePaperwhite = !document.body.classList.contains('paperwhite-mode');

        // Play open/close first, then apply theme mid-animation
        if (bookBtn) {
            bookBtn.classList.add('is-animating');
            bookBtn.classList.toggle('is-open', willBePaperwhite);
        }

        window.setTimeout(() => {
            const isPaperwhite = document.body.classList.toggle('paperwhite-mode');
            localStorage.setItem('wwaijd_theme', isPaperwhite ? 'paperwhite' : 'ui');
            if (isPaperwhite && window.speechSynthesis && window.speechSynthesis.speaking) {
                window.speechSynthesis.cancel();
            }
            updateThemeToggleButton(isPaperwhite, false);
            document.dispatchEvent(new CustomEvent('wwaijd:theme'));
        }, 280);
    };

    initPaperwhiteTheme();

    // On phones the menu is one row to swipe: bring the current page into view.
    const nav = document.querySelector('.header-nav');
    const currentPage = nav?.querySelector('[aria-current="page"]');
    if (currentPage) nav.scrollLeft = currentPage.offsetLeft - nav.offsetLeft - 12;

    // Translation menu on Bible pages
    const versionDropdown = document.getElementById('versionDropdown');
    const versionButton = versionDropdown?.querySelector('.version-btn');
    if (versionButton) {
        const setOpen = (open) => {
            versionDropdown.classList.toggle('open', open);
            versionButton.setAttribute('aria-expanded', String(open));
        };
        setOpen(false);
        versionButton.addEventListener('click', () => setOpen(!versionDropdown.classList.contains('open')));
        document.addEventListener('click', (e) => {
            if (!versionDropdown.contains(e.target)) setOpen(false);
        });
        document.addEventListener('keydown', (e) => {
            if (e.key === 'Escape' && versionDropdown.classList.contains('open')) {
                setOpen(false);
                versionButton.focus();
            }
        });
    }
});
