(function () {
    const SUCCESS_CLASS = 'alert-success';
    const ERROR_CLASS = 'alert-error';
    const HIDDEN_CLASS = 'hidden';
    const configElement = document.getElementById('barcode-config');
    const BARCODE_ENDPOINT = (configElement && configElement.dataset && configElement.dataset.barcodeEndpoint)
        ? configElement.dataset.barcodeEndpoint
        : '/barcode_scan';
    const LABEL_ENDPOINT = (configElement && configElement.dataset && configElement.dataset.labelEndpoint)
        ? configElement.dataset.labelEndpoint
        : '/label_scan';
    const BARCODE_MODE = (configElement && configElement.dataset && configElement.dataset.barcodeMode)
        ? configElement.dataset.barcodeMode.toLowerCase()
        : 'product';
    const SCAN_ERROR_MESSAGE = (configElement && configElement.dataset && configElement.dataset.barcodeError)
        ? configElement.dataset.barcodeError
        : 'Nie znaleziono produktu o podanym kodzie kreskowym.';
    const isLabelMode = BARCODE_MODE === 'label';
    const isAutoMode = BARCODE_MODE === 'auto';

    const speechSupport = () => 'speechSynthesis' in window;

    const getResultElements = () => Array.from(document.querySelectorAll('[data-barcode-result]'));
    const getErrorElements = () => Array.from(document.querySelectorAll('[data-barcode-error]'));

    const hideElement = (element) => {
        if (!element || element.classList.contains(HIDDEN_CLASS)) {
            return;
        }
        element.classList.add(HIDDEN_CLASS);
    };

    const showElement = (element, text, className) => {
        if (!element) {
            return;
        }
        element.textContent = text;
        element.classList.remove(HIDDEN_CLASS, SUCCESS_CLASS, ERROR_CLASS);
        if (className) {
            element.classList.add(className);
        }
    };

    const speak = (message, { onStart, onBlocked } = {}) => {
        if (!speechSupport() || !message) {
            return;
        }
        try {
            window.speechSynthesis.cancel();
            const utterance = new SpeechSynthesisUtterance(message);
            utterance.lang = 'pl-PL';
            if (onStart) {
                utterance.onstart = onStart;
            }
            utterance.onerror = (event) => {
                // Przegladarka nie mowi, dopoki strona nie dostanie klikniecia lub klawisza
                if (event.error === 'not-allowed' && onBlocked) {
                    onBlocked();
                }
            };
            window.speechSynthesis.speak(utterance);
        } catch (error) {
            console.warn('Nie udało się odtworzyć komunikatu głosowego', error);
        }
    };

    const pieces = (count) => {
        if (count === 1) {
            return '1 sztuka';
        }
        const few = count % 10 >= 2 && count % 10 <= 4 && !(count % 100 >= 12 && count % 100 <= 14);
        return `${count} ${few ? 'sztuki' : 'sztuk'}`;
    };

    window.magazynVoice = { speak, pieces };

    // Zadania ida po kolei: stan pakowania jest w ciasteczku sesji, wiec dwa
    // rownoczesne skany nadpisalyby sobie nawzajem licznik.
    let lastRequest = Promise.resolve();
    const enqueue = (task) => {
        const run = lastRequest.then(task);
        lastRequest = run.catch(() => {});
        return run;
    };

    const REQUEST_TIMEOUT_MS = 20000;

    // Blad z trescia do wypowiedzenia; unknownCode tylko wtedy, gdy serwer nie zna kodu
    const requestError = (message, unknownCode) => Object.assign(new Error(message), { unknownCode });

    // body === undefined: odczyt; retry: co ma zrobic czlowiek, gdy sie nie udalo
    const request = async (url, body, { csrfToken, retry = 'Spróbuj ponownie' } = {}) => {
        const token = csrfToken || document.getElementById('barcode-csrf-token')?.value || '';
        let response;
        try {
            response = await fetch(url, {
                signal: AbortSignal.timeout(REQUEST_TIMEOUT_MS),
                ...(body === undefined ? {} : {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json', 'X-CSRFToken': token },
                    body: JSON.stringify(body)
                })
            });
        } catch (error) {
            throw requestError(`Brak połączenia. ${retry}`, false);
        }
        const data = await response.json().catch(() => null);
        if (response.ok && data) {
            return data;
        }
        if (data && data.error) {
            throw requestError(data.error, response.status === 404);
        }
        // Strona logowania albo odrzucony token formularza
        const sessionLost = response.redirected || [400, 401, 403].includes(response.status);
        throw requestError(
            sessionLost ? 'Sesja wygasła. Zaloguj się ponownie' : `Błąd serwera. ${retry}`, false
        );
    };

    window.magazynApi = { enqueue, request };

    const focusScannerInput = (input) => {
        if (!input) {
            return;
        }
        const active = document.activeElement;
        if (active && active !== document.body && active !== document.documentElement) {
            const tagName = active.tagName ? active.tagName.toLowerCase() : '';
            const isTextual = ['input', 'textarea', 'select'].includes(tagName) || active.isContentEditable;
            if (isTextual && active !== input) {
                return;
            }
        }
        input.focus({ preventScroll: true });
        input.select();
    };

    // Skrocona nazwa z serwera (domain/product_short_names.py), ta sama na ekranie i w odczycie
    const shortName = (item) => item.short_name || item.name || 'Produkt';

    // tts_message zawiera pelny komunikat z kontekstem (np. remanent: "Produkt. 3 z 5")
    const buildProductSpeechText = (data) => data.tts_message || data.tts_name || shortName(data);

    const buildLabelInfoText = (data) => {
        const products = Array.isArray(data.products) ? data.products : [];
        const headline = data.order_id ? `Paczka ${data.order_id}` : '';
        const summary = products
            .map((item) => shortName(item) + (item.quantity ? ` x${item.quantity}` : ''))
            .join(' | ');
        return [headline, summary].filter(Boolean).join(' — ');
    };

    const buildLabelSpeechText = (data) => {
        const products = Array.isArray(data.products) ? data.products : [];
        // Use delivery_method for better description (e.g., "Paczkomat InPost")
        const deliveryMethod = data.delivery_method || data.courier_code || 'paczka';
        if (!products.length) {
            return deliveryMethod;
        }
        const names = products.map((item) => (
            item.quantity > 1 ? `${shortName(item)}, ${pieces(item.quantity)}` : shortName(item)
        ));
        return `${deliveryMethod} zawiera: ${names.join(', ')}`;
    };

    const buildPackingSpeechText = (packing) => {
        if (!packing) {
            return '';
        }
        if (packing.blocked) {
            return packing.blocked;
        }
        return packing.done < packing.total
            ? `Spakowane ${packing.done} z ${packing.total}`
            : 'Spakowano';
    };

    const showSuccess = (data, asLabel) => {
        const info = asLabel ? buildLabelInfoText(data) : (data.tts_name || shortName(data));
        const message = asLabel
            ? (info || 'Znaleziono paczkę.')
            : (info ? `Znaleziono produkt: ${info}` : 'Znaleziono produkt.');
        getResultElements().forEach((element) => showElement(element, message, SUCCESS_CLASS));
        getErrorElements().forEach((element) => hideElement(element));
        const speechMessage = asLabel ? buildLabelSpeechText(data) : buildProductSpeechText(data);
        // Glos potwierdza tylko trafienie; zly produkt to sama nazwa
        const packed = buildPackingSpeechText(data.packing);
        speak(packed ? `${speechMessage}. ${packed}` : speechMessage);
        // Powiadom strony ktore chca reagowac na wynik skanu (np. remanent)
        document.dispatchEvent(new CustomEvent('barcode:scanned', { detail: data }));
    };

    const UNKNOWN_CODE_SPEECH = 'Nie rozpoznano. Zeskanuj ponownie';

    const showError = (message, speech) => {
        const errorMessage = message || SCAN_ERROR_MESSAGE;
        getErrorElements().forEach((element) => showElement(element, errorMessage, ERROR_CLASS));
        getResultElements().forEach((element) => hideElement(element));
        speak(speech || errorMessage);
    };

    const fetchBarcode = (endpoint, barcode, csrfToken) => (
        request(endpoint, { barcode }, { csrfToken, retry: 'Zeskanuj ponownie' })
    );

    const detectBarcodeType = (barcode) => {
        // EAN-13: 13 cyfr i zaczyna się od "69"
        const isEan13 = /^\d{13}$/.test(barcode);
        const startsWithSixtyNine = barcode.startsWith('69');
        
        if (isEan13 && startsWithSixtyNine) {
            return 'product';
        }
        return 'label';
    };

    const submitBarcode = (barcode, options) => {
        const { csrfToken, input } = options || {};
        if (!barcode) {
            showError('Wprowadź kod kreskowy.');
            if (input) {
                input.value = '';
                focusScannerInput(input);
            }
            return;
        }

        if (BARCODE_MODE === 'custom') {
            // Strona sama obsluguje kod (np. zbieranie zamowien)
            document.dispatchEvent(new CustomEvent('barcode:custom', { detail: { barcode } }));
            if (input) {
                input.value = '';
                focusScannerInput(input);
            }
            return;
        }

        let endpoints;
        if (isLabelMode) {
            endpoints = [{ url: LABEL_ENDPOINT, asLabel: true }];
        } else if (isAutoMode) {
            // Auto-detection: check if it's EAN (13 digits starting with "69")
            const detectedType = detectBarcodeType(barcode);
            if (detectedType === 'product') {
                // Try product endpoint first, then label as fallback
                endpoints = [
                    { url: BARCODE_ENDPOINT, asLabel: false },
                    { url: LABEL_ENDPOINT, asLabel: true }
                ];
            } else {
                // Try label endpoint first, then product as fallback
                endpoints = [
                    { url: LABEL_ENDPOINT, asLabel: true },
                    { url: BARCODE_ENDPOINT, asLabel: false }
                ];
            }
        } else {
            endpoints = [{ url: BARCODE_ENDPOINT, asLabel: false }];
        }

        const resetInput = () => {
            if (input) {
                input.value = '';
                focusScannerInput(input);
            }
        };

        const scan = async () => {
            try {
                for (const { url, asLabel } of endpoints) {
                    try {
                        showSuccess(await fetchBarcode(url, barcode, csrfToken), asLabel);
                        return;
                    } catch (error) {
                        if (!error.unknownCode) {
                            throw error;
                        }
                    }
                }
                showError(SCAN_ERROR_MESSAGE, UNKNOWN_CODE_SPEECH);
                document.dispatchEvent(new CustomEvent('barcode:failed', { detail: { barcode } }));
            } catch (error) {
                showError(error.message);
            } finally {
                resetInput();
            }
        };

        enqueue(scan);
    };

    // Global barcode scanner detector - detects fast keyboard input from BT scanners
    // without stealing focus from other inputs
    class GlobalBarcodeDetector {
        constructor(options) {
            this.buffer = '';
            this.lastKeyTime = 0;
            // Skanery Bluetooth potrafia zrobic przerwe w srodku kodu. Za krotki limit
            // kasowal poczatek i zostawala sama koncowka.
            this.maxScannerGap = options.maxScannerGap || 300; // ms
            // W zwyklych polach formularza tylko tempo skanera, zeby nie przejac pisania
            this.maxFieldGap = options.maxFieldGap || 50; // ms
            this.minBarcodeLength = options.minBarcodeLength || 4;
            this.onScan = options.onScan || (() => {});
            this.enabled = true;
        }

        isInputElement(element) {
            if (!element) return false;
            const tagName = element.tagName ? element.tagName.toLowerCase() : '';
            return ['input', 'textarea', 'select'].includes(tagName) || element.isContentEditable;
        }

        // Pola przeznaczone na kody: ukryte pole skanera i pola recznego wpisywania
        isScannerField(element) {
            return Boolean(element) && (
                element.id === 'barcode-scanner-input'
                || (element.dataset && element.dataset.barcodeSource === 'manual')
            );
        }

        // W polu na kod jest cala tresc, nawet gdy przerwa wyzerowala bufor
        completeCode(field) {
            const typed = field ? field.value.trim() : '';
            const isFullEan = /^\d{13}$/.test(this.buffer);
            return !isFullEan && typed.endsWith(this.buffer) ? typed : this.buffer;
        }

        handleKeyDown(event) {
            if (!this.enabled) return;

            const active = document.activeElement;
            const inInputField = this.isInputElement(active);
            const inScannerField = this.isScannerField(active);
            const maxGap = inInputField && !inScannerField ? this.maxFieldGap : this.maxScannerGap;
            // Czas nacisniecia, nie obslugi: zajeta strona nie udaje przerwy w skanie
            const now = event.timeStamp;

            if (this.buffer && now - this.lastKeyTime > maxGap) {
                this.buffer = '';
            }

            if (event.key === 'Enter' && this.buffer.length >= this.minBarcodeLength) {
                const barcode = this.completeCode(inScannerField ? active : null);
                this.buffer = '';

                // Always block propagation when we have a barcode to process.
                // Without this, the hidden input keydown handler also fires,
                // causing a double POST and scanned_qty += 2.
                event.preventDefault();
                event.stopPropagation();
                if (inInputField && active.value) {
                    active.value = '';
                }

                this.onScan(barcode);
                return;
            }

            // Only capture printable characters
            if (event.key.length === 1 && !event.ctrlKey && !event.altKey && !event.metaKey) {
                this.buffer += event.key;
                this.lastKeyTime = now;
            }
        }
    }

    document.addEventListener('DOMContentLoaded', () => {
        const hiddenInput = document.getElementById('barcode-scanner-input');
        const csrfElement = document.getElementById('barcode-csrf-token');
        const csrfToken = csrfElement ? csrfElement.value : '';

        // Initialize global barcode detector
        const globalDetector = new GlobalBarcodeDetector({
            minBarcodeLength: 4,
            onScan: (barcode) => {
                console.log('[Scanner] Detected barcode:', barcode, 'mode:', BARCODE_MODE);
                if (BARCODE_MODE === 'disabled') {
                    // Strona ma wlasny handler - globalny skaner nie robi nic
                    return;
                }
                submitBarcode(barcode, {
                    csrfToken,
                    input: hiddenInput
                });
            }
        });

        // Listen globally for keyboard events
        document.addEventListener('keydown', (event) => {
            globalDetector.handleKeyDown(event);
        }, true); // Use capture phase to intercept before other handlers

        // Keep hidden input for backward compatibility and explicit scanning
        // W trybie disabled strona ma wlasna obsluge - nie uzywaj hidden input
        if (BARCODE_MODE !== 'disabled') {
            focusScannerInput(hiddenInput);
            if (hiddenInput) {
                hiddenInput.addEventListener('keydown', (event) => {
                    if (event.key === 'Enter') {
                        event.preventDefault();
                        submitBarcode(hiddenInput.value.trim(), {
                            csrfToken,
                            input: hiddenInput
                        });
                    }
                });
                // Reduced aggressiveness - only refocus after longer delay and if nothing else focused
                hiddenInput.addEventListener('blur', () => {
                    setTimeout(() => {
                        if (!globalDetector.isInputElement(document.activeElement)) {
                            focusScannerInput(hiddenInput);
                        }
                    }, 500);
                });
            }
        }

        document.querySelectorAll('[data-barcode-source="manual"]').forEach((input) => {
            const form = input.form;
            if (form) {
                form.addEventListener('submit', (event) => {
                    event.preventDefault();
                    submitBarcode(input.value.trim(), {
                        csrfToken,
                        input
                    });
                });
            } else {
                input.addEventListener('keydown', (event) => {
                    if (event.key === 'Enter') {
                        event.preventDefault();
                        submitBarcode(input.value.trim(), {
                            csrfToken,
                            input
                        });
                    }
                });
            }
            // Don't auto-refocus from manual inputs - let user control focus
        });

        document.addEventListener('barcode:scan', (event) => {
            const detail = event.detail || {};
            const barcode = detail.barcode;
            if (!barcode) {
                return;
            }
            submitBarcode(barcode, {
                csrfToken,
                input: hiddenInput
            });
        });
    });
})();
