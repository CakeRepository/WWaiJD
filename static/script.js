// The chat on the home page. Shared page features live in site.js.

document.addEventListener('DOMContentLoaded', () => {
    const form = document.getElementById('questionForm');
    const input = document.getElementById('questionInput');
    const askButton = document.getElementById('askButton');
    const clearInputBtn = document.getElementById('clearInputBtn');
    const clearChatBtn = document.getElementById('clearChatBtn');
    const chatMessages = document.getElementById('chatMessages');
    const welcomeCard = document.getElementById('chatWelcomeCard');
    const scrollButton = document.getElementById('scrollToBottomBtn');
    const versionSelect = document.getElementById('versionSelector');
    const toolSelect = document.getElementById('toolSelector');
    const tonePills = document.querySelectorAll('.tone-pill');
    const chatStatus = document.getElementById('chatStatus');
    if (!form) return;

    const IDLE_TIMEOUT = 200000; // Longer than the server itself waits, so its own message comes first.

    const TOOLS = {
        ask: { placeholder: 'Ask Athelstan a question...', endpoint: '/api/ask-stream', field: 'question', label: '' },
        study: { placeholder: 'Enter a topic for a short Bible study...', endpoint: '/api/study-stream', field: 'topic', label: 'Bible study' },
        prayer: { placeholder: 'What would you like a prayer for?', endpoint: '/api/prayer-stream', field: 'request', label: 'Prayer' },
        parable: { placeholder: 'Enter a topic for a modern parable...', endpoint: '/api/parable-stream', field: 'topic', label: 'Parable' },
        search: { placeholder: 'Describe the verses you are looking for...', endpoint: '/api/search', field: 'query', label: 'Find verses' }
    };

    let mode = 'balanced';
    let activeRequest = null; // { controller, bubble }

    // ---- Small helpers ----

    function escapeHtml(text) {
        const holder = document.createElement('div');
        holder.textContent = text || '';
        return holder.innerHTML;
    }

    async function copyText(text, button, doneLabel = 'Copied') {
        const original = button.dataset.label || button.textContent;
        button.dataset.label = original;
        try {
            await navigator.clipboard.writeText(text);
            button.textContent = doneLabel;
        } catch (err) {
            button.textContent = 'Could not copy';
        }
        setTimeout(() => { button.textContent = original; }, 2000);
    }

    const nearBottom = () => chatMessages.scrollHeight - chatMessages.scrollTop - chatMessages.clientHeight < 120;

    function scrollToBottom(smooth = false) {
        chatMessages.scrollTo({ top: chatMessages.scrollHeight, behavior: smooth ? 'smooth' : 'instant' });
    }

    function renderMarkdown(text) {
        // Without both libraries, show plain text: the model's words are never trusted as HTML.
        const html = window.marked && window.DOMPurify
            ? DOMPurify.sanitize(marked.parse(text), { FORBID_TAGS: ['img', 'style', 'form', 'input', 'a', 'svg', 'math'], FORBID_ATTR: ['style', 'id', 'class'] })
            : `<p>${escapeHtml(text).replace(/\n{2,}/g, '</p><p>').replace(/\n/g, '<br>')}</p>`;
        const holder = document.createElement('div');
        holder.innerHTML = html;
        linkReferences(holder);
        return holder;
    }

    // ---- Bible references ----

    const BOOKS = '(?:[1-2]\\s?(?:Samuel|Kings|Chronicles|Corinthians|Thessalonians|Timothy|Peter)|[1-3]\\s?John|Genesis|Exodus|Leviticus|Numbers|Deuteronomy|Joshua|Judges|Ruth|Ezra|Nehemiah|Esther|Job|Psalms?|Proverbs|Ecclesiastes|Song of (?:Solomon|Songs)|Isaiah|Jeremiah|Lamentations|Ezekiel|Daniel|Hosea|Joel|Amos|Obadiah|Jonah|Micah|Nahum|Habakkuk|Zephaniah|Haggai|Zechariah|Malachi|Matthew|Mark|Luke|John|Acts|Romans|Galatians|Ephesians|Philippians|Colossians|Titus|Philemon|Hebrews|James|Jude|Revelation)';

    function linkReferences(root) {
        const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
        const nodes = [];
        while (walker.nextNode()) nodes.push(walker.currentNode);
        nodes.forEach((node) => {
            const pattern = new RegExp(`\\b(${BOOKS})\\s+(\\d{1,3}):(\\d{1,3})(?:\\s?[-–]\\s?(\\d{1,3}))?`, 'g');
            const pieces = document.createDocumentFragment();
            let last = 0;
            for (const match of node.data.matchAll(pattern)) {
                const [text, book, chapter, start, end] = match;
                const link = document.createElement('a');
                link.className = 'bible-ref-link';
                link.textContent = text;
                link.href = `/bible/${versionSelect.value}/${encodeURIComponent(book)}/${chapter}#${start}`;
                link.target = '_blank';
                link.rel = 'noopener';
                Object.assign(link.dataset, { book, chapter, start, end: end || start });
                pieces.append(node.data.slice(last, match.index), link);
                last = match.index + text.length;
            }
            if (last) {
                pieces.append(node.data.slice(last));
                node.replaceWith(pieces);
            }
        });
    }

    let tooltip = null;
    let tooltipTimer = null;
    let previewRequest = null;

    const hidePreviewSoon = () => {
        clearTimeout(tooltipTimer);
        tooltipTimer = setTimeout(() => {
            previewRequest?.abort();
            tooltip?.classList.remove('visible');
        }, 250);
    };

    function showReferencePreview(link) {
        clearTimeout(tooltipTimer);
        const reference = link.textContent;
        if (!tooltip) {
            tooltip = document.createElement('div');
            tooltip.className = 'bible-tooltip';
            tooltip.setAttribute('role', 'status');
            tooltip.addEventListener('mouseenter', () => clearTimeout(tooltipTimer));
            tooltip.addEventListener('mouseleave', hidePreviewSoon);
            document.body.appendChild(tooltip);
        }
        const show = (text) => {
            tooltip.innerHTML = '<div class="tooltip-reference"></div><div class="tooltip-text"></div>';
            tooltip.firstChild.textContent = reference;
            tooltip.lastChild.textContent = text;
            tooltip.classList.add('visible');
            const rect = link.getBoundingClientRect();
            const box = tooltip.getBoundingClientRect();
            tooltip.style.left = `${Math.max(10, Math.min(rect.left, window.innerWidth - box.width - 10))}px`;
            const below = rect.bottom + 8;
            tooltip.style.top = `${below + box.height > window.innerHeight ? Math.max(10, rect.top - box.height - 8) : below}px`;
        };
        previewRequest?.abort();
        previewRequest = new AbortController();
        show('Loading verse…');
        const { book, chapter, start, end } = link.dataset;
        const query = new URLSearchParams({ book, chapter, verse_start: start, verse_end: end, version: versionSelect.value });
        fetch(`/api/verse-preview?${query}`, { signal: previewRequest.signal })
            .then((response) => response.json().then((data) => show(response.ok ? data.text : 'We could not find that verse. Please check it in your Bible.')))
            .catch((err) => { if (err.name !== 'AbortError') show('The verse could not be loaded.'); });
    }

    const referenceIn = (e) => e.target.closest?.('.bible-ref-link');
    chatMessages.addEventListener('pointerover', (e) => {
        const link = referenceIn(e);
        if (!link || e.pointerType === 'touch') return;
        clearTimeout(tooltipTimer);
        tooltipTimer = setTimeout(() => showReferencePreview(link), 200);
    });
    chatMessages.addEventListener('pointerout', (e) => { if (referenceIn(e)) hidePreviewSoon(); });
    chatMessages.addEventListener('focusin', (e) => { if (referenceIn(e)?.matches(':focus-visible')) showReferencePreview(referenceIn(e)); });
    chatMessages.addEventListener('focusout', (e) => { if (referenceIn(e)) hidePreviewSoon(); });

    // ---- Bubbles ----

    function addUserBubble(text, label) {
        welcomeCard.style.display = 'none';
        const bubble = document.createElement('div');
        bubble.className = 'chat-bubble user-bubble';
        bubble.innerHTML = '<div class="user-bubble-content"></div>';
        bubble.firstChild.textContent = label ? `${label}: ${text}` : text;
        chatMessages.appendChild(bubble);
    }

    function addAnswerBubble(label) {
        const element = document.createElement('div');
        element.className = 'chat-bubble ai-bubble';
        element.innerHTML = `
            <div class="ai-bubble-header">
                <div class="ai-avatar-badge"><span aria-hidden="true">✨</span><span class="avatar-title">Athelstan</span></div>
                <span class="mode-pill"></span>
            </div>
            <div class="care-slot"></div>
            <div class="ai-bubble-body answer-text"><div class="typing-dots" aria-hidden="true"><span></span><span></span><span></span></div></div>
            <p class="bubble-notice" hidden></p>
            <details class="ai-passages-drawer" hidden>
                <summary class="passages-toggle-btn"><span>📖 Scripture used (<span class="passages-count">0</span>)</span></summary>
                <div class="passages-drawer-content passages-container"></div>
            </details>
            <div class="ai-bubble-actions" hidden></div>
            <p class="bubble-reminder" hidden>Written by AI, which can be wrong. Check it against Scripture and people you trust.</p>
            <div class="ai-followups" hidden></div>`;
        element.querySelector('.mode-pill').textContent = label;
        chatMessages.appendChild(element);
        scrollToBottom(true);
        const find = (selector) => element.querySelector(selector);
        return {
            element, body: find('.answer-text'), notice: find('.bubble-notice'), care: find('.care-slot'),
            drawer: find('.ai-passages-drawer'), passages: find('.passages-container'), count: find('.passages-count'),
            actions: find('.ai-bubble-actions'), reminder: find('.bubble-reminder'), followups: find('.ai-followups')
        };
    }

    function addAction(bubble, label, onClick) {
        const button = document.createElement('button');
        button.type = 'button';
        button.className = 'ghost-button';
        button.textContent = label;
        button.addEventListener('click', () => onClick(button));
        bubble.actions.appendChild(button);
        bubble.actions.hidden = false;
        return button;
    }

    function showNotice(bubble, text) {
        bubble.notice.textContent = text;
        bubble.notice.hidden = !text;
        if (text) chatStatus.textContent = text;
    }

    function showCare(bubble) {
        bubble.care.replaceChildren(document.getElementById('careTemplate').content.cloneNode(true));
    }

    function showPassages(bubble, passages) {
        if (!passages.length) return;
        bubble.count.textContent = passages.length;
        bubble.drawer.hidden = false;
        bubble.passages.replaceChildren(...passages.map((passage) => {
            const item = document.createElement('div');
            item.className = 'passage-item bubble-passage-item';
            const link = document.createElement('a');
            link.className = 'passage-reference';
            link.textContent = passage.reference;
            link.target = '_blank';
            link.rel = 'noopener';
            const verse = String(passage.verses || '').split('-')[0];
            link.href = `/bible/${passage.version || 'kjv'}/${encodeURIComponent(passage.book)}/${passage.chapter}${verse ? '#' + verse : ''}`;
            const text = document.createElement('div');
            text.className = 'passage-text';
            text.textContent = passage.text;
            item.append(link, text);
            return item;
        }));
    }

    function showFollowups(bubble) {
        const ideas = [
            ['📖 More verses', 'search', null],
            ['🙏 A prayer for this', 'prayer', null],
            ['🚶 One step today', 'ask', 'What is one small, practical step I could take today about this: ']
        ];
        ideas.forEach(([label, tool, prefix]) => {
            const button = document.createElement('button');
            button.type = 'button';
            button.className = 'followup-chip-btn';
            button.textContent = label;
            button.addEventListener('click', () => submit((prefix || '') + bubble.topic, tool, bubble.topic));
            bubble.followups.appendChild(button);
        });
        bubble.followups.hidden = false;
    }

    function shareAnswer(answerId, button) {
        if (button.dataset.path) {
            copyText(location.origin + button.dataset.path, button, 'Link copied');
            return;
        }
        if (!button.dataset.confirmed) {
            button.dataset.confirmed = 'yes';
            button.textContent = 'Publish it and copy the link?';
            button.title = 'Your question and this answer will be public, and listed on the Questions page.';
            showNotice(button.bubble, 'Sharing makes your question and this answer public on the Questions page. Press the button again to go ahead.');
            return;
        }
        button.disabled = true;
        request('/api/share', { answer_id: answerId })
            .then((response) => response.json())
            .then((data) => {
                button.dataset.path = data.share_path;
                button.dataset.label = 'Copy link';
                showNotice(button.bubble, `Your answer is public at ${location.origin}${data.share_path}`);
                return copyText(location.origin + data.share_path, button, 'Link copied');
            })
            .catch((err) => {
                button.textContent = 'Share';
                delete button.dataset.confirmed;
                showNotice(button.bubble, err.message);
            })
            .finally(() => { button.disabled = false; });
    }

    function toggleListen(text, button) {
        const speech = window.speechSynthesis;
        const speaking = speech.speaking;
        speech.cancel();
        if (speaking) return;
        const utterance = new SpeechSynthesisUtterance(text);
        utterance.rate = 0.95;
        utterance.onend = utterance.onerror = () => { button.textContent = 'Listen'; };
        button.textContent = 'Stop listening';
        speech.speak(utterance);
    }

    // ---- Asking ----

    async function request(url, body, signal) {
        let response;
        try {
            response = await fetch(url, {
                method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body), signal
            });
        } catch (err) {
            if (err.name === 'AbortError') throw err;
            throw new Error('We could not reach the site. Please check your connection and try again.');
        }
        if (!response.ok) {
            const data = await response.json().catch(() => ({}));
            throw new Error(data.error || 'Something went wrong on our side. Please try again in a few minutes.');
        }
        return response;
    }

    async function* readEvents(response, onActivity) {
        const reader = response.body.getReader();
        const decoder = new TextDecoder();
        let buffer = '';
        for (;;) {
            const { done, value } = await reader.read();
            if (done) return;
            onActivity();
            buffer += decoder.decode(value, { stream: true });
            const messages = buffer.split('\n\n');
            buffer = messages.pop();
            for (const message of messages) {
                const match = message.match(/^event: ([\w-]+)\ndata: (.+)$/s);
                if (match) yield [match[1], JSON.parse(match[2])];
            }
        }
    }

    function setBusy(busy) {
        askButton.classList.toggle('is-stop', busy);
        askButton.setAttribute('aria-label', busy ? 'Stop this answer' : 'Send');
        askButton.title = busy ? 'Stop' : 'Send';
        document.getElementById('btnIcon').hidden = busy;
        document.getElementById('btnStop').hidden = !busy;
        chatMessages.setAttribute('aria-busy', String(busy));
    }

    async function submit(text, tool = toolSelect.value, topic = text) {
        activeRequest?.controller.abort();
        window.speechSynthesis?.cancel();

        const settings = TOOLS[tool];
        const controller = new AbortController();
        const current = activeRequest = { controller };
        addUserBubble(text, settings.label);
        const bubble = addAnswerBubble(settings.label || `${mode[0].toUpperCase()}${mode.slice(1)} focus`);
        bubble.topic = topic;
        setBusy(true);
        chatStatus.textContent = 'Athelstan is answering.';

        let answer = '';
        let frame = 0;
        let finished = false;
        let timedOut = false;
        let idleTimer = 0;
        let following = false;
        const stayAwake = () => {
            clearTimeout(idleTimer);
            idleTimer = setTimeout(() => { timedOut = true; controller.abort(); }, IDLE_TIMEOUT);
        };
        const draw = () => {
            frame = 0;
            const follow = nearBottom();
            bubble.body.replaceChildren(...renderMarkdown(answer).childNodes);
            if (follow) scrollToBottom();
        };

        try {
            stayAwake();
            const body = { [settings.field]: text, mode, version: versionSelect.value };
            const response = await request(settings.endpoint, body, controller.signal);
            if (tool === 'search') {
                const data = await response.json();
                bubble.body.textContent = data.count ? 'These passages are the closest match in meaning.' : 'No passages fit. Please try other words.';
                showPassages(bubble, data.passages);
                bubble.drawer.open = true;
                chatStatus.textContent = `Found ${data.count} passages.`;
                scrollToBottom(true);
                return;
            }
            for await (const [event, data] of readEvents(response, stayAwake)) {
                if (event === 'queue_update') {
                    showNotice(bubble, `Someone else is being answered. You are number ${data.position} in line.`);
                } else if (event === 'care') {
                    showCare(bubble);
                } else if (event === 'passages') {
                    showNotice(bubble, '');
                    showPassages(bubble, data.passages || []);
                } else if (event === 'chunk') {
                    answer += data.text;
                    frame = frame || requestAnimationFrame(draw);
                } else if (event === 'error') {
                    throw new Error(data.error);
                } else if (event === 'done') {
                    finished = true;
                    bubble.answerId = data.answer_id;
                }
            }
            if (!finished) throw new Error('The connection dropped before the answer was finished.');

            cancelAnimationFrame(frame);
            draw();
            following = nearBottom();
            addAction(bubble, 'Copy', (button) => copyText(answer, button));
            if (bubble.answerId) {
                const share = addAction(bubble, 'Share', (button) => shareAnswer(bubble.answerId, button));
                share.bubble = bubble;
            }
            if (window.speechSynthesis) {
                addAction(bubble, 'Listen', (button) => toggleListen(bubble.body.innerText, button));
            }
            bubble.reminder.hidden = false;
            if (tool === 'ask') showFollowups(bubble);
            chatStatus.textContent = 'Athelstan has finished answering.';
        } catch (err) {
            cancelAnimationFrame(frame);
            if (answer) draw(); else bubble.body.replaceChildren();
            const stopped = err.name === 'AbortError' && !timedOut;
            const reason = timedOut ? 'This is taking too long.' : err.message;
            showNotice(bubble, stopped ? 'You stopped this answer.' : answer ? `${reason} The answer above is not complete.` : reason);
            addAction(bubble, 'Try again', () => submit(text, tool, topic));
        } finally {
            clearTimeout(idleTimer);
            if (activeRequest === current) {
                activeRequest = null;
                setBusy(false);
            }
            if (following || nearBottom()) scrollToBottom(true);
        }
    }

    // ---- Controls ----

    function resizeInput() {
        input.style.height = 'auto';
        input.style.height = `${input.scrollHeight}px`;
        clearInputBtn.style.display = input.value.trim() ? 'inline-flex' : 'none';
    }

    askButton.addEventListener('click', (e) => {
        // While an answer is being written this is a Stop button, even if a new question is typed.
        if (!activeRequest) return;
        e.preventDefault();
        activeRequest.controller.abort();
    });
    form.addEventListener('submit', (e) => {
        e.preventDefault();
        const text = input.value.trim();
        if (!text) return;
        input.value = '';
        resizeInput();
        submit(text);
    });
    input.addEventListener('input', resizeInput);
    input.addEventListener('keydown', (e) => {
        // isComposing: Enter also confirms a word in Japanese, Chinese and Korean keyboards.
        if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) {
            e.preventDefault();
            if (input.value.trim()) form.requestSubmit();
        }
    });
    clearInputBtn.addEventListener('click', () => {
        input.value = '';
        resizeInput();
        input.focus();
    });

    toolSelect.addEventListener('change', () => {
        input.placeholder = TOOLS[toolSelect.value].placeholder;
        document.body.dataset.tool = toolSelect.value;
        input.focus();
    });
    document.body.dataset.tool = toolSelect.value;

    tonePills.forEach((pill) => pill.addEventListener('click', () => {
        mode = pill.dataset.mode;
        tonePills.forEach((other) => {
            other.classList.toggle('is-active', other === pill);
            other.setAttribute('aria-pressed', String(other === pill));
        });
    }));

    document.querySelectorAll('.starter-pill').forEach((pill) => {
        pill.addEventListener('click', () => submit(pill.dataset.question, 'ask'));
    });

    clearChatBtn.addEventListener('click', () => {
        activeRequest?.controller.abort();
        window.speechSynthesis?.cancel();
        chatMessages.replaceChildren(welcomeCard);
        welcomeCard.style.display = '';
        chatStatus.textContent = '';
        input.focus();
    });

    chatMessages.addEventListener('scroll', () => {
        scrollButton.style.display = nearBottom() ? 'none' : 'inline-flex';
    });
    scrollButton.addEventListener('click', () => scrollToBottom(true));

    // Links such as /?q=... fill in the box. The reader sends it, so a refresh,
    // a crawler or somebody else's link never asks on their behalf.
    resizeInput();
    if (input.value.trim()) input.focus();
});
