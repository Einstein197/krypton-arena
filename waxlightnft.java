(() => {
    clearTimeout(window.autoFireT);
    clearInterval(window.tabSwitcher);
    clearTimeout(window.shopTimer);

    window.forceClick = function(el) {
        if (!el) return;
        const opts = { bubbles: true, cancelable: true, view: window };
        el.dispatchEvent(new PointerEvent('pointerdown', opts));
        el.dispatchEvent(new MouseEvent('mousedown', opts));
        el.dispatchEvent(new PointerEvent('pointerup', opts));
        el.dispatchEvent(new MouseEvent('mouseup', opts));
        el.click();
    };

    window.lastUpgradeTry = 0;
    window.lastShardTry = 0;
    window.lastRepairTry = 0;
    window.repairState = 'IDLE';
    window.repairTimer = 0;
    window.lastSolvedCheckTime = 0;
    window.lastTabSwitchTime = Date.now();

    window.shopState = 'IDLE';
    window.shopBuyCount = 0;
    window.shopTimer = 0;

    const tabOrder = ['Rig', 'Shards'];
    const SCROLL_Y = 120;(() => {
    clearTimeout(window.autoFireT);
    clearInterval(window.tabSwitcher);
    clearTimeout(window.shopTimer);

    window.forceClick = function(el) {
        if (!el) return;
        const opts = { bubbles: true, cancelable: true, view: window };
        el.dispatchEvent(new PointerEvent('pointerdown', opts));
        el.dispatchEvent(new MouseEvent('mousedown', opts));
        el.dispatchEvent(new PointerEvent('pointerup', opts));
        el.dispatchEvent(new MouseEvent('mouseup', opts));
        el.click();
    };

    window.lastUpgradeTry = 0;
    window.lastShardTry = 0;
    window.lastRepairTry = 0;
    window.lastWalletTry = 0;
    window.repairState = 'IDLE';
    window.repairTimer = 0;
    window.lastSolvedCheckTime = 0;
    window.lastTabSwitchTime = Date.now();

    window.shopState = 'IDLE';
    window.shopBuyCount = 0;
    window.shopTimer = 0;

    const tabOrder = ['Rig', 'Shards', 'Wallet', 'Shop'];
    const SCROLL_Y = 120;
    const FUEL_TARGET = 20; // 👈 buy 20 Fuel Cells per Shop visit

    const currentUrl = window.location.href.toLowerCase();
    if (currentUrl.includes('tab=shop')) window.tabCycleIndex = 3;
    else if (currentUrl.includes('tab=claim') || currentUrl.includes('tab=wallet')) window.tabCycleIndex = 2;
    else if (currentUrl.includes('tab=shard')) window.tabCycleIndex = 1;
    else window.tabCycleIndex = 0;

    console.log(`⏱ Script executed at: ${new Date().toLocaleTimeString()} — 4-tab 5m cycle, buying ${FUEL_TARGET} Fuel Cells on Shop`);

    window.tabSwitcher = setInterval(() => {
        const now = Date.now();
        if (now - window.lastTabSwitchTime < 300000) return; // 5 minutes
        if (window.repairState !== 'IDLE' || window.shopState !== 'IDLE') {
            window.lastTabSwitchTime = now - 290000;
            return;
        }

        window.tabCycleIndex = (window.tabCycleIndex + 1) % tabOrder.length;
        const nextName = tabOrder[window.tabCycleIndex];

        const tabs = [...document.querySelectorAll('button[role="tab"]')];
        let nextTab = tabs.find(t => t.textContent.trim() === nextName);
        if (!nextTab) {
            nextTab = [...document.querySelectorAll('button')].find(t => t.textContent.trim() === nextName);
        }

        if (nextTab) {
            window.forceClick(nextTab);
            window.lastTabSwitchTime = now;
            console.log(`⏱ Switched to ${nextName} at ${new Date().toLocaleTimeString()} (5m timer)`);

            if (nextName === 'Shop') {
                window.shopState = 'BUYING';
                window.shopBuyCount = 0;
                window.shopTimer = Date.now();
            }

            setTimeout(() => {
                window.scrollTo({ top: SCROLL_Y, behavior: 'auto' });
                const containers = [
                    document.querySelector('.starfield'),
                    document.documentElement,
                    document.body
                ];
                for (const c of containers) {
                    if (c && c.scrollHeight > c.clientHeight) {
                        c.scrollTop = SCROLL_Y;
                        break;
                    }
                }
            }, 400);
        } else {
            console.log(`⚠️ Could not find tab button for "${nextName}"`);
        }
    }, 5000);

    window.autoPlay = function() {
        try {
            const upperBody = document.body.innerText.toUpperCase();
            const allButtons = [...document.querySelectorAll('button')];
            const getBtn = (kw) => allButtons.find(b =>
                b.textContent.trim().toUpperCase().includes(kw) && !b.disabled
            );
            const now = Date.now();

            // --- Shop: Buy Fuel Cell 20 times ---
            if (window.shopState !== 'IDLE') {
                if (window.shopBuyCount >= FUEL_TARGET) {
                    window.shopState = 'IDLE';
                    console.log(`✅ Finished buying ${FUEL_TARGET} Fuel Cells, resuming.`);
                    window.autoFireT = setTimeout(window.autoPlay, 150);
                    return;
                }

                const confirmFuelBtn = allButtons.find(b =>
                    b.textContent.trim().toUpperCase().includes('CONFIRM FUEL CELL PURCHASE') && !b.disabled
                );
                const buyFuelBtn = allButtons.find(b =>
                    b.textContent.trim().toUpperCase().includes('BUY A FUEL CELL') && !b.disabled
                );

                if (confirmFuelBtn && now - window.shopTimer > 800) {
                    window.forceClick(confirmFuelBtn);
                    window.shopBuyCount++;
                    window.shopTimer = now;
                    console.log(`⛽ Confirmed Fuel Cell #${window.shopBuyCount} at ${new Date().toLocaleTimeString()}`);
                    window.autoFireT = setTimeout(window.autoPlay, 1200);
                    return;
                } else if (buyFuelBtn && now - window.shopTimer > 1000) {
                    window.forceClick(buyFuelBtn);
                    window.shopTimer = now;
                    console.log(`⛽ Clicked Buy Fuel Cell at ${new Date().toLocaleTimeString()}`);
                    window.autoFireT = setTimeout(window.autoPlay, 800);
                    return;
                }

                window.autoFireT = setTimeout(window.autoPlay, 200);
                return;
            }

            // --- Quick Repair Check ---
            const symbolNames = ['ROCKET', 'PLANET', 'CRYSTAL', 'STAR'];
            const symbolButtons = allButtons.filter(b =>
                symbolNames.some(s => b.textContent.trim().toUpperCase() === s)
            );
            const checkVisible =
                upperBody.includes('QUICK REPAIR CHECK') || symbolButtons.length >= 2;

            if (checkVisible) {
                if (window.repairState === 'IDLE') {
                    window.repairState = 'WAITING_CHECK';
                    window.repairTimer = now;
                }

                if (window.repairState === 'WAITING_CHECK' && now - window.repairTimer >= 1500) {
                    let target = null;
                    for (const s of symbolNames) {
                        if (upperBody.includes(`TAP THE ${s}`)) {
                            target = s;
                            break;
                        }
                    }
                    if (target) {
                        const choiceBtn = allButtons.find(b =>
                            b.textContent.trim().toUpperCase() === target && !b.disabled
                        );
                        if (choiceBtn) {
                            window.forceClick(choiceBtn);
                            console.log(`✅ Repair check: clicked ${target} at ${new Date().toLocaleTimeString()}`);
                            window.repairState = 'ANSWERED';
                            window.repairTimer = now;
                            window.lastSolvedCheckTime = now;
                        }
                    }
                }

                if (window.repairState === 'ANSWERED' && now - window.repairTimer >= 2000) {
                    window.repairState = 'IDLE';
                }

                window.autoFireT = setTimeout(window.autoPlay, 150);
                return;
            } else {
                if (window.repairState !== 'IDLE') {
                    window.repairState = 'IDLE';
                }
            }

            if (now - window.lastSolvedCheckTime < 1500) {
                window.autoFireT = setTimeout(window.autoPlay, 150);
                return;
            }

            const shardBtn = allButtons.find(b => {
                if (b.disabled) return false;
                const text = b.textContent.replace(/\s+/g, '').trim();
                return text === '3' || text === '⚡3';
            });

            let drillBitBtn = null;
            const drillHeader = [...document.querySelectorAll('div, li, section')].find(el => {
                const t = el.textContent.trim().toUpperCase();
                return t.includes('DRILL BIT LV') && !t.includes('HARVEST DRONE') && !t.includes('SHARD SCANNER');
            });
            if (drillHeader) {
                drillBitBtn = [...drillHeader.querySelectorAll('button')].find(b => !b.disabled);
            }

            const repair = getBtn('REPAIR') || getBtn('FIX');
            const deep = getBtn('DEEP SCAN');
            const fire = getBtn('FIRE DRILL');
            const walletBtn = getBtn('CLAIM') || getBtn('COLLECT') || getBtn('WITHDRAW');

            if (repair && now - window.lastRepairTry > 5000) {
                window.forceClick(repair);
                window.lastRepairTry = now;
                window.repairState = 'WAITING_CHECK';
                window.repairTimer = now;
                console.log(`🔧 Clicked Repair at ${new Date().toLocaleTimeString()}`);
                window.autoFireT = setTimeout(window.autoPlay, 1500);
                return;
            } else if (shardBtn && now - window.lastShardTry > 2000) {
                window.forceClick(shardBtn);
                window.lastShardTry = now;
            } else if (drillBitBtn && now - window.lastUpgradeTry > 1500) {
                window.forceClick(drillBitBtn);
                window.lastUpgradeTry = now;
            } else if (walletBtn && now - window.lastWalletTry > 1500) {
                window.forceClick(walletBtn);
                window.lastWalletTry = now;
            } else if (deep) {
                window.forceClick(deep);
            } else if (fire) {
                window.forceClick(fire);
            }
        } catch (err) {
            console.error('AutoPlay error:', err);
        }
        window.autoFireT = setTimeout(window.autoPlay, Math.floor(Math.random() * 70) + 50);
    };

    window.autoPlay();
    console.log(`✅ Auto running: 4-tab 5m cycle (Rig → Shards → Wallet → Shop), buys ${FUEL_TARGET} Fuel Cells.`);
})();


    const currentUrl = window.location.href.toLowerCase();
    else if (currentUrl.includes('tab=shard')) window.tabCycleIndex = 1;
    else window.tabCycleIndex = 0;

    console.log(`⏱ Script executed at: ${new Date().toLocaleTimeString()} — 2-tab 5m cycle;

    window.tabSwitcher = setInterval(() => {
        const now = Date.now();
        if (now - window.lastTabSwitchTime < 300000) return; // 5 minutes
        if (window.repairState !== 'IDLE' || window.shopState !== 'IDLE') {
            window.lastTabSwitchTime = now - 290000;
            return;
        }

        window.tabCycleIndex = (window.tabCycleIndex + 1) % tabOrder.length;
        const nextName = tabOrder[window.tabCycleIndex];

        const tabs = [...document.querySelectorAll('button[role="tab"]')];
        let nextTab = tabs.find(t => t.textContent.trim() === nextName);
        if (!nextTab) {
            nextTab = [...document.querySelectorAll('button')].find(t => t.textContent.trim() === nextName);
        }

        if (nextTab) {
            window.forceClick(nextTab);
            window.lastTabSwitchTime = now;
            console.log(`⏱ Switched to ${nextName} at ${new Date().toLocaleTimeString()} (5m timer)`);

            setTimeout(() => {
                window.scrollTo({ top: SCROLL_Y, behavior: 'auto' });
                const containers = [
                    document.querySelector('.starfield'),
                    document.documentElement,
                    document.body
                ];
                for (const c of containers) {
                    if (c && c.scrollHeight > c.clientHeight) {
                        c.scrollTop = SCROLL_Y;
                        break;
                    }
                }
            }, 400);
        } else {
            console.log(`⚠️ Could not find tab button for "${nextName}"`);
        }
    }, 5000);

    window.autoPlay = function() {
        try {
            const upperBody = document.body.innerText.toUpperCase();
            const allButtons = [...document.querySelectorAll('button')];
            const getBtn = (kw) => allButtons.find(b =>
                b.textContent.trim().toUpperCase().includes(kw) && !b.disabled
            );
            const now = Date.now();

                window.autoFireT = setTimeout(window.autoPlay, 200);
                return;
            }

            // --- Quick Repair Check ---
            const symbolNames = ['ROCKET', 'PLANET', 'CRYSTAL', 'STAR'];
            const symbolButtons = allButtons.filter(b =>
                symbolNames.some(s => b.textContent.trim().toUpperCase() === s)
            );
            const checkVisible =
                upperBody.includes('QUICK REPAIR CHECK') || symbolButtons.length >= 2;

            if (checkVisible) {
                if (window.repairState === 'IDLE') {
                    window.repairState = 'WAITING_CHECK';
                    window.repairTimer = now;
                }

                if (window.repairState === 'WAITING_CHECK' && now - window.repairTimer >= 1500) {
                    let target = null;
                    for (const s of symbolNames) {
                        if (upperBody.includes(`TAP THE ${s}`)) {
                            target = s;
                            break;
                        }
                    }
                    if (target) {
                        const choiceBtn = allButtons.find(b =>
                            b.textContent.trim().toUpperCase() === target && !b.disabled
                        );
                        if (choiceBtn) {
                            window.forceClick(choiceBtn);
                            console.log(`✅ Repair check: clicked ${target} at ${new Date().toLocaleTimeString()}`);
                            window.repairState = 'ANSWERED';
                            window.repairTimer = now;
                            window.lastSolvedCheckTime = now;
                        }
                    }
                }

                if (window.repairState === 'ANSWERED' && now - window.repairTimer >= 2000) {
                    window.repairState = 'IDLE';
                }

                window.autoFireT = setTimeout(window.autoPlay, 150);
                return;
            } else {
                if (window.repairState !== 'IDLE') {
                    window.repairState = 'IDLE';
                }
            }

            if (now - window.lastSolvedCheckTime < 1500) {
                window.autoFireT = setTimeout(window.autoPlay, 150);
                return;
            }

            const shardBtn = allButtons.find(b => {
                if (b.disabled) return false;
                const text = b.textContent.replace(/\s+/g, '').trim();
                return text === '3' || text === '⚡3';
            });

            let drillBitBtn = null;
            const drillHeader = [...document.querySelectorAll('div, li, section')].find(el => {
                const t = el.textContent.trim().toUpperCase();
                return t.includes('DRILL BIT LV') && !t.includes('HARVEST DRONE') && !t.includes('SHARD SCANNER');
            });
            if (drillHeader) {
                drillBitBtn = [...drillHeader.querySelectorAll('button')].find(b => !b.disabled);
            }

            const repair = getBtn('REPAIR') || getBtn('FIX');
            const deep = getBtn('DEEP SCAN');
            const fire = getBtn('FIRE DRILL');

            if (repair && now - window.lastRepairTry > 5000) {
                window.forceClick(repair);
                window.lastRepairTry = now;
                window.repairState = 'WAITING_CHECK';
                window.repairTimer = now;
                console.log(`🔧 Clicked Repair at ${new Date().toLocaleTimeString()}`);
                window.autoFireT = setTimeout(window.autoPlay, 1500);
                return;
            } else if (shardBtn && now - window.lastShardTry > 2000) {
                window.forceClick(shardBtn);
                window.lastShardTry = now;
            } else if (drillBitBtn && now - window.lastUpgradeTry > 1500) {
                window.forceClick(drillBitBtn);
                window.lastUpgradeTry = now;
            } else if (deep) {
                window.forceClick(deep);
            } else if (fire) {
                window.forceClick(fire);
            }
        } catch (err) {
            console.error('AutoPlay error:', err);
        }
        window.autoFireT = setTimeout(window.autoPlay, Math.floor(Math.random() * 70) + 50);
    };

    window.autoPlay();
    console.log(`✅ Auto running: 4-tab 5m cycle (Rig → Shards));
})();