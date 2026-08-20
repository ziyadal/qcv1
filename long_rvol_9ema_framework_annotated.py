from AlgorithmImports import *  # Import QuantConnect's core algorithm, data, indicator, and framework types.

from collections import defaultdict, deque  # defaultdict stores grouped volume history; deque stores recent bars efficiently.
from dataclasses import dataclass  # dataclass gives us a compact container for bar snapshots.
from datetime import time, timedelta  # time is used for market-clock checks; timedelta is used for consolidators and horizons.
import math  # math is used for NaN checks on fundamental values.


@dataclass  # This makes the class below a simple structured container.
class BarSnapshot:
    end_time: datetime  # The timestamp when the consolidated bar closes.
    open: float  # The bar's opening price.
    high: float  # The highest price reached during the bar.
    low: float  # The lowest price reached during the bar.
    close: float  # The bar's closing price.
    volume: float  # The total traded volume for the bar.
    ema: float  # The 9 EMA value associated with the bar timeframe.


class LongRvol9EmaFrameworkAlgorithm(QCAlgorithm):  # Main QuantConnect algorithm class.
    def initialize(self) -> None:  # QuantConnect calls initialize once at startup.
        self.set_start_date(2025, 1, 1)  # Backtest start date for the first test window.
        self.set_end_date(2026, 8, 19)  # Backtest end date for the first test window.
        self.set_cash(25000)  # Start the backtest with 25k in cash.
        self.settings.seed_initial_prices = True  # Seed prices during warmup so indicators can initialize more smoothly.

        self._session_symbol = self.add_equity("SPY", Resolution.MINUTE).symbol  # Add SPY to anchor schedule rules to a U.S. market calendar.
        self.set_benchmark(self._session_symbol)  # Use SPY as the benchmark.

        self.universe_settings.asynchronous = True  # Allow universe selection updates to happen asynchronously.
        self.universe_settings.resolution = Resolution.MINUTE  # Request minute data for selected symbols.
        self.universe_settings.fill_forward = False  # Avoid synthetic bars when no trades occur.
        self.universe_settings.extended_market_hours = False  # Use regular market hours only.
        self.add_universe_selection(LargeCapProfitableUniverseSelectionModel(max_universe_size=50))  # Add the custom universe filter. should enable after initial filter 

        self._cash_buffer_percent = 0.10  # Keep at least 10% of portfolio value in cash at all times.
        self.settings.free_portfolio_value_percentage = self._cash_buffer_percent  # Tell LEAN to preserve a minimum idle-cash reserve.
        self._target_position_percent = 0.09  # Target 9% per trade so a full 10-position basket still leaves cash unused.

        self._alpha = LongRvol9EmaAlphaModel(target_position_percent=self._target_position_percent)  # Create the alpha model that scans RVOL and emits long signals.
        self.add_alpha(self._alpha)  # Register the alpha model with the framework.

        self.set_portfolio_construction(InsightWeightingPortfolioConstructionModel())  # Size positions from the per-insight weight instead of going all-in on a single signal.
        self.add_risk_management(ProfitTargetAndMaxLossRiskManagementModel(0.02, 1000))  # Take profit at a 2% gain on the position and cut any trade whose dollar loss reaches $1,000.
        self.set_execution(ImmediateExecutionModel())  # Send trades immediately when targets change.

        # Keep v1 intraday-only until real exit logic exists.
        self.schedule.on(  # Register a scheduled event.
            self.date_rules.every_day(self._session_symbol),  # Run on every U.S. trading day.
            self.time_rules.at(15, 55),  # Trigger five minutes before the closing bell.
            self._flatten_end_of_day  # Call the end-of-day liquidation method.
        )

        self.set_warm_up(timedelta(days=20), Resolution.MINUTE)  # Warm up with 20 calendar days of minute data.

    def _flatten_end_of_day(self) -> None:  # Scheduled helper that exits open positions.
        self.liquidate()  # Close everything because exit rules are not fully specified yet.


class ProfitTargetAndMaxLossRiskManagementModel(RiskManagementModel):  # Custom risk model that exits positions on a fixed profit target or a fixed dollar loss cap.
    def __init__(self, profit_target_percent: float = 0.02, max_loss_dollars: float = 1000) -> None:  # Store the take-profit and hard-loss thresholds for each trade.
        self._profit_target_percent = profit_target_percent  # A 2% move above entry takes profit on the position.
        self._max_loss_dollars = max_loss_dollars  # A $1,000 unrealized loss forces the trade closed.

    def manage_risk(self, algorithm: QCAlgorithm, targets: list[PortfolioTarget]) -> list[PortfolioTarget]:  # QuantConnect calls this each time targets are generated.
        risk_adjusted_targets = []  # Collect liquidation targets for any symbols that hit an exit condition.
        for security in algorithm.securities.values():  # Check every active security for profit-target or max-loss violations.
            if not security.invested:  # Skip symbols without an open position.
                continue  # Move to the next security.

            average_price = security.holdings.average_price  # Read the average fill price for the open position.
            if average_price <= 0:  # Guard against invalid or uninitialized entry prices.
                continue  # Skip malformed holdings data.

            return_from_entry = (security.price - average_price) / average_price  # Measure the percentage move from the entry price.
            unrealized_profit = security.holdings.unrealized_profit  # Read the current unrealized PnL in dollars for the position.

            if return_from_entry >= self._profit_target_percent:  # Exit the trade after it gains 2% from the average entry price.
                risk_adjusted_targets.append(PortfolioTarget(security.symbol, 0))  # Instruct the framework to flatten the winner and realize the gain.
                continue  # Skip the loss check once the profit target already triggered.

            if unrealized_profit <= -self._max_loss_dollars:  # Exit the trade once its unrealized loss reaches or exceeds $1,000.
                risk_adjusted_targets.append(PortfolioTarget(security.symbol, 0))  # Instruct the framework to flatten the loser and cap the damage.

        return risk_adjusted_targets  # Return any stop-loss liquidations that should override the original targets.


class LargeCapProfitableUniverseSelectionModel(FundamentalUniverseSelectionModel):  # Universe model using fundamental filters.
    def __init__(self, max_universe_size: int = 50) -> None:  # Accept a cap on how many stocks survive the universe filter.
        super().__init__(True, None)  # Enable fundamental data in the base universe model.
        self._max_universe_size = max_universe_size  # Store the max number of symbols to keep.

    def select(self, algorithm: QCAlgorithm, fundamental: list[Fundamental]) -> list[Symbol]:  # QuantConnect calls this to choose symbols.
        candidates = []  # Collect symbols that satisfy all base filters.
        for asset in fundamental:  # Inspect every fundamental candidate from the framework universe.
            if not asset.has_fundamental_data:  # Skip assets without usable fundamentals.
                continue  # Move to the next asset.
            if asset.price < 30 or asset.price > 500:  # Enforce the user-defined price band.
                continue  # Reject stocks outside the allowed price range.
            if asset.market_cap < 5_000_000_000:  # Enforce the minimum market capitalization.
                continue  # Reject smaller-cap names.
            if not self._has_positive_quarterly_eps(asset):  # Require positive EPS in the most recent reported quarter.
                continue  # Reject companies with non-positive recent quarterly EPS.
            candidates.append(asset)  # Keep the asset if it passes all filters.

        liquid = sorted(candidates, key=lambda x: x.dollar_volume, reverse=True)  # Prefer the most liquid names first.
        return [asset.symbol for asset in liquid[: self._max_universe_size]]  # Return only the top N symbols by dollar volume.

    def _has_positive_quarterly_eps(self, asset: Fundamental) -> bool:  # Check whether the latest reported quarter had positive EPS.
        eps_paths = [  # Candidate attribute paths for recent quarterly EPS.
            ("earning_reports", "basic_eps", "three_months"),  # Preferred field for the latest quarter's basic EPS using the current basic share count.
            ("earning_reports", "diluted_eps", "three_months"),  # Fallback to diluted EPS, which assumes extra potential shares from options, RSUs, warrants, or convertibles and is therefore usually lower.
        ]
        for path in eps_paths:  # Try each path until one resolves to a usable number.
            current = asset  # Start the lookup from the root fundamental object.
            try:  # Field availability can vary by asset, so protect attribute lookup.
                for part in path:  # Walk the nested attribute chain.
                    current = getattr(current, part)  # Descend one level into the fundamental object.
                value = float(current)  # Convert the resolved object to a float.
            except Exception:  # Any missing field or conversion problem means this path failed.
                continue  # Try the next candidate path.
            if not math.isnan(value):  # Ignore invalid numeric values.
                return value > 0  # Return True only if the resolved value is positive.
        return False  # Return False if no valid recent quarterly EPS field is available.


class LongRvol9EmaAlphaModel(AlphaModel):  # Framework alpha model that decides when to go long.
    name = "LongRvol9EmaAlphaModel"  # Human-readable name for logging and framework internals.

    def __init__(  # Configure the alpha model with scan and RVOL settings.
        self,
        scan_time: time = time(9, 45),  # Run the intraday RVOL ranking at 9:45 a.m. ET by default.
        max_ranked_symbols: int = 10,  # Keep the top 10 names by RVOL after filtering.
        rvol_lookback_days: int = 20,  # Build the RVOL baseline from the most recent 20 trading sessions.
        insight_horizon: timedelta = timedelta(hours=6),  # Keep each long insight alive through most of the session so the stop-loss and end-of-day flatten govern exits instead of a short timer. valid untill SL or TP or EOD.
        target_position_percent: float = 0.09,  # Target percent for each individual long signal so total exposure stays below 100%.
    ) -> None:
        super().__init__()  # Initialize the base AlphaModel.
        self._scan_time = scan_time  # Store the scan time.
        self._max_ranked_symbols = max_ranked_symbols  # Store the scan rank cutoff.
        self._rvol_lookback_days = rvol_lookback_days  # Store the number of trading sessions used for the RVOL baseline.
        self._insight_horizon = insight_horizon  # Store how long bullish insights last.
        self._target_position_percent = target_position_percent  # Store the fixed target allocation for each trade.
        self._states: dict[Symbol, SymbolState] = {}  # Hold one per-symbol state object for every active security.
        self._last_scan_date = None  # Track the last date on which the alpha model reset daily state.

    def update(self, algorithm: QCAlgorithm, data: Slice) -> list[Insight]:  # Called on each new data slice.
        if algorithm.is_warming_up:  # Do nothing while the algorithm is still warming indicators and history.
            return []  # No insights can be trusted during warmup.

        today = algorithm.time.date()  # Read the current trading date from the algorithm clock.
        if self._last_scan_date != today:  # Detect the first call for a new session.
            self._last_scan_date = today  # Mark today as the active session date.
            for state in self._states.values():  # Reset every tracked symbol for the new session.
                state.reset_for_session(today)  # Clear daily flags, volumes, and bar history.

        insights = []  # Collect any new long signals emitted during this update.

        for symbol, state in self._states.items():  # Process each tracked symbol independently.
            if symbol not in data.bars:  # Skip symbols that have no fresh minute bar in this slice.
                continue  # Move to the next symbol.

            bar = data.bars[symbol]  # Grab the current minute bar.
            state.update_intraday_volume(bar)  # Add the latest volume to the session cumulative total.

            if state.pending_breakout_high is not None:  # Only check for entry if a pullback bar already set a trigger level.
                if (  # Confirm the trade has not fired yet and that price has broken above the trigger level.
                    not state.trade_taken_today
                    and algorithm.securities[symbol].invested is False
                    and bar.high > state.pending_breakout_high
                ):
                    state.trade_taken_today = True  # Mark that this symbol already took its daily trade.
                    state.pending_breakout_high = None  # Clear the trigger price because it has been used.
                    state.pending_timeframe = None  # Clear the timeframe tag for the consumed trigger.
                    insights.append(  # Emit a bullish framework insight for downstream portfolio logic.
                        Insight.price(
                            symbol,  # The symbol to trade.
                            self._insight_horizon,  # How long the signal remains valid.
                            InsightDirection.UP,  # This is a long signal.
                            weight=self._target_position_percent,  # Request a fixed-size allocation per trade instead of scaling up to 100% on a lone signal.
                        )
                    )

        if algorithm.time.time() >= self._scan_time:  # Once the scan time has passed, select the day’s eligible names.
            self._run_scan_if_needed(algorithm)  # Run the ranking scan once per day.

        return insights  # Return all new signals generated in this update.

    def on_securities_changed(self, algorithm: QCAlgorithm, changes: SecurityChanges) -> None:  # Called when the universe adds or removes symbols.
        for security in changes.added_securities:  # Handle new symbols entering the universe.
            symbol = security.symbol  # Read the symbol identifier.
            if symbol in self._states:  # Ignore duplicates if a state already exists.//r
                continue  # Move to the next added security.

            state = SymbolState(  # Build a dedicated state machine for the symbol.
                algorithm=algorithm,  # Give the state object access to the algorithm for history and consolidators.
                symbol=symbol,  # Store which symbol this state belongs to.
                rvol_lookback_days=self._rvol_lookback_days,  # Use the alpha model’s RVOL lookback setting.
            )
            self._states[symbol] = state  # Register the new symbol state.

        for security in changes.removed_securities:  # Handle symbols leaving the universe.
            symbol = security.symbol  # Read the removed symbol.
            state = self._states.pop(symbol, None)  # Remove and fetch the stored state, if any.
            if state is None:  # Skip if the state was already absent.
                continue  # Move to the next removed security.
            state.dispose()  # Remove consolidators and clean up resources for the symbol.

    def _run_scan_if_needed(self, algorithm: QCAlgorithm) -> None:  # Rank symbols by RVOL once per session.
        today = algorithm.time.date()  # Read the current trading date.
        already_scanned = any(state.scan_completed_today for state in self._states.values())  # Detect whether today’s ranking already happened.
        if already_scanned:  # Prevent multiple scan passes during the same day.
            return  # Exit early because the scan has already run.

        ranked = []  # Collect (rvol, state) pairs for eligible symbols.
        for state in self._states.values():  # Evaluate each symbol state.
            state.scan_completed_today = True  # Mark the state as scanned for today.
            rvol = state.relative_volume()  # Compute cumulative intraday RVOL versus same-time historical baseline.
            if rvol is None or rvol <= 1:  # Require usable RVOL data and at least above-average volume.
                continue  # Skip symbols without meaningful relative volume.
            if not state.has_positive_open_drive():  # Require price to still be above the session open.
                continue  # Skip symbols that do not show early bullish drive.
            ranked.append((rvol, state))  # Keep the symbol for later ranking.

        ranked.sort(key=lambda x: x[0], reverse=True)  # Sort descending so the strongest RVOL names come first.
        top_symbols = {state.symbol for _, state in ranked[: self._max_ranked_symbols]}  # Keep only the top N symbols.

        for state in self._states.values():  # Apply the scan result to every tracked state.
            state.selected_in_scan = state.symbol in top_symbols  # Mark whether the symbol is allowed to trade today.


class SymbolState:  # Per-symbol state machine holding intraday indicators, flags, and bar history.
    # These thresholds translate discretionary chart language into explicit machine rules for v1.
    two_minute_support_bars = 7  # Require the last 7 two-minute closes to remain above the 2-minute 9 EMA.
    five_minute_support_bars = 3  # Require 3 five-minute closes above the 5-minute 9 EMA before backup entries.
    pullback_pierce_limit = 0.0015  # Allow the low to come within roughly 0.15% of the EMA.
    max_pullback_depth_from_ema = 0.0035  # Reject pullbacks that pierce too deeply below the EMA.
    max_pullback_range_to_signal = 0.0125  # Reject overly wide pullback bars to avoid chaotic candles.

    def __init__(self, algorithm: QCAlgorithm, symbol: Symbol, rvol_lookback_days: int) -> None:  # Create a new symbol state object.
        self.algorithm = algorithm  # Store the parent algorithm reference for data access and API calls.
        self.symbol = symbol  # Store which symbol this state manages.
        self._rvol_lookback_days = rvol_lookback_days  # Store the number of trading sessions used for RVOL baselines.

        self.ema2 = ExponentialMovingAverage(9)  # Track the 9 EMA for the 2-minute timeframe.
        self.ema5 = ExponentialMovingAverage(9)  # Track the 9 EMA for the 5-minute timeframe.
        self._bars2: deque[BarSnapshot] = deque(maxlen=30)  # Keep recent 2-minute bars for setup validation.
        self._bars5: deque[BarSnapshot] = deque(maxlen=30)  # Keep recent 5-minute bars for backup setup validation.

        self._baseline_cumulative_volume = self._load_volume_profile()  # Build the historical same-time cumulative volume baseline.

        self._consolidator2 = TradeBarConsolidator(timedelta(minutes=2))  # Aggregate minute bars into 2-minute bars.
        self._consolidator2.data_consolidated += self._on_two_minute_bar  # Route finished 2-minute bars into the handler.
        self.algorithm.subscription_manager.add_consolidator(symbol, self._consolidator2)  # Attach the 2-minute consolidator to the symbol feed.

        self._consolidator5 = TradeBarConsolidator(timedelta(minutes=5))  # Aggregate minute bars into 5-minute bars.
        self._consolidator5.data_consolidated += self._on_five_minute_bar  # Route finished 5-minute bars into the handler.
        self.algorithm.subscription_manager.add_consolidator(symbol, self._consolidator5)  # Attach the 5-minute consolidator to the symbol feed.

        self.reset_for_session(self.algorithm.time.date())  # Initialize all daily state for the current session.

    def dispose(self) -> None:  # Clean up consolidators when the symbol leaves the universe.
        self.algorithm.subscription_manager.remove_consolidator(self.symbol, self._consolidator2)  # Detach the 2-minute consolidator.
        self.algorithm.subscription_manager.remove_consolidator(self.symbol, self._consolidator5)  # Detach the 5-minute consolidator.

    def reset_for_session(self, session_date: date) -> None:  # Reset daily counters and setup flags at the start of each session.
        self.session_date = session_date  # Store the current session date.
        self.day_open = None  # Clear the session opening price until the first minute bar arrives.
        self.cumulative_volume = 0  # Reset cumulative intraday volume.
        self.scan_completed_today = False  # Allow the daily RVOL scan to run again.
        self.selected_in_scan = False  # Clear eligibility until the scan ranks the symbol.
        self.trade_taken_today = False  # Permit a new trade for the new session.
        self.two_minute_invalidated = False  # Reset the 2-minute setup invalidation flag.
        self.five_minute_invalidated = False  # Reset the 5-minute setup invalidation flag.
        self.pending_breakout_high = None  # Clear any stored trigger price from a prior session.
        self.pending_timeframe = None  # Clear whether the pending trigger came from 2-minute or 5-minute logic.
        self.first_two_minute_pullback_consumed = False  # Allow the first 2-minute pullback setup of the day.
        self.first_five_minute_pullback_consumed = False  # Allow the first 5-minute backup setup of the day.
        self._bars2.clear()  # Remove all cached 2-minute bars from the previous session.
        self._bars5.clear()  # Remove all cached 5-minute bars from the previous session.
        self.ema2.reset()  # Reset the 2-minute EMA indicator.
        self.ema5.reset()  # Reset the 5-minute EMA indicator.

    def update_intraday_volume(self, bar: TradeBar) -> None:  # Update open price and running volume with each new minute bar.
        if self.day_open is None:  # The first minute bar defines the day’s opening price.
            self.day_open = bar.open  # Store the opening price.
        self.cumulative_volume += bar.volume  # Add this minute’s volume to the running session total.

    def has_positive_open_drive(self) -> bool:  # Simple v1 momentum gate for the morning scan.
        security = self.algorithm.securities[self.symbol]  # Read the live security object.
        if self.day_open is None:  # If no open was recorded, we cannot judge bullish drive.
            return False  # Fail the open-drive check.
        return security.price > self.day_open  # Pass only if current price is above the session open.

    def relative_volume(self) -> float | None:  # Compute cumulative RVOL at the current minute of the session.
        minute_offset = self._session_minute_offset(self.algorithm.time)  # Convert the current time into minutes since 9:30 a.m.
        baseline = self._baseline_cumulative_volume.get(minute_offset)  # Look up average historical cumulative volume for this minute offset.
        if baseline is None or baseline <= 0:  # Missing or zero baseline means RVOL cannot be computed safely.
            return None  # Return no RVOL value.
        return self.cumulative_volume / baseline  # Return the ratio of current volume to average same-time cumulative volume.

    def _load_volume_profile(self) -> dict[int, float]:  # Build an average cumulative volume curve by minute offset.
        history = self.algorithm.history(self.symbol, timedelta(days=self._rvol_lookback_days * 3), Resolution.MINUTE)  # Pull enough minute history to cover the desired number of sessions.
        if history.empty:  # If history failed, there is no baseline profile.
            return {}  # Return an empty baseline.

        daily_profiles = defaultdict(lambda: defaultdict(float))  # Store raw per-session minute volumes before cumulating them.
        try:  # History indexing format can vary, so handle both common cases.
            rows = history.loc[self.symbol]  # Prefer the symbol-specific slice when history returns a multi-index DataFrame.
        except Exception:  # Fall back if history already returned a symbol-specific frame.
            rows = history  # Use the full frame directly.

        for end_time, row in rows.iterrows():  # Walk through every historical minute bar.
            local_time = end_time.time()  # Extract the bar time component.
            if local_time < time(9, 30) or local_time > time(16, 0):  # Ignore anything outside regular trading hours.
                continue  # Skip extended-hours bars.
            session = end_time.date()  # Group bars by trading session date.
            minute_offset = self._session_minute_offset(end_time)  # Convert the timestamp into a minute-since-open bucket.
            daily_profiles[session][minute_offset] += float(row["volume"])  # Accumulate raw volume for that session and minute bucket.

        if not daily_profiles:  # If nothing valid was loaded, there is no baseline to build.
            return {}  # Return an empty baseline.

        sessions = sorted(daily_profiles.keys())[-self._rvol_lookback_days :]  # Keep only the most recent 20 trading sessions for the RVOL baseline.
        cumulative_profiles = defaultdict(list)  # Store cumulative-volume samples for each minute offset across sessions.
        for session in sessions:  # Build one cumulative curve per session.
            running = 0.0  # Start cumulative volume at zero for the session.
            for minute_offset in sorted(daily_profiles[session].keys()):  # Walk forward through the session minute buckets.
                running += daily_profiles[session][minute_offset]  # Add this bucket’s raw volume into the running cumulative total.
                cumulative_profiles[minute_offset].append(running)  # Save the session’s cumulative value for this minute offset.

        averages = {}  # Store the final average cumulative profile by minute offset.
        for minute_offset, samples in cumulative_profiles.items():  # Average samples across sessions for each offset.
            if samples:  # Only compute an average when at least one sample exists.
                averages[minute_offset] = sum(samples) / len(samples)  # Save the mean cumulative volume for this minute offset.
        return averages  # Return the completed baseline curve.

    def _on_two_minute_bar(self, sender: object, bar: TradeBar) -> None:  # Handle each completed 2-minute bar.
        self.ema2.update(bar.end_time, bar.close)  # Feed the 2-minute close into the 2-minute EMA.
        if not self.ema2.is_ready:  # Wait until the EMA has enough data.
            return  # Do not evaluate setups yet.

        snapshot = BarSnapshot(  # Freeze the current 2-minute bar plus EMA into a simple record.
            end_time=bar.end_time,  # Store when the bar closed.
            open=bar.open,  # Store the bar open.
            high=bar.high,  # Store the bar high.
            low=bar.low,  # Store the bar low.
            close=bar.close,  # Store the bar close.
            volume=bar.volume,  # Store the bar volume.
            ema=float(self.ema2.current.value),  # Store the current 2-minute EMA value.
        )
        self._bars2.append(snapshot)  # Add the snapshot to the rolling 2-minute history.

        if not self.selected_in_scan or self.trade_taken_today:  # Only evaluate entries for scanned symbols that have not traded yet.
            return  # Skip setup logic otherwise.

        if snapshot.close < snapshot.ema:  # A close below the 2-minute EMA invalidates the primary setup.
            self.two_minute_invalidated = True  # Mark the 2-minute setup as broken for the day.
            if self.pending_timeframe == "2m":  # If a pending 2-minute trigger existed, it is no longer valid.
                self.pending_breakout_high = None  # Clear the stored breakout level.
                self.pending_timeframe = None  # Clear the trigger source tag.
            return  # Stop processing this 2-minute bar.

        if self.two_minute_invalidated:  # Once invalidated, do not allow fresh 2-minute setups later in the day.
            return  # Exit immediately.

        if snapshot.end_time.time() < time(9, 44):  # Avoid evaluating too early before enough opening bars have formed.
            return  # Wait until the first valid setup window.

        if not self._support_held(self._bars2, self.two_minute_support_bars):  # Require consecutive closes above the EMA before the pullback.
            return  # Reject the setup if support has not held.

        if self.first_two_minute_pullback_consumed:  # Only allow the first qualified 2-minute pullback.
            return  # Ignore later pullbacks.

        if self._is_orderly_pullback(snapshot):  # Test whether the current bar qualifies as the first orderly pullback.
            self.pending_breakout_high = snapshot.high  # Store the trigger price to break on the next bar.
            self.pending_timeframe = "2m"  # Tag the pending trigger as a 2-minute setup.
            self.first_two_minute_pullback_consumed = True  # Prevent further 2-minute pullback signals today.

    def _on_five_minute_bar(self, sender: object, bar: TradeBar) -> None:  # Handle each completed 5-minute bar.
        self.ema5.update(bar.end_time, bar.close)  # Feed the 5-minute close into the 5-minute EMA.
        if not self.ema5.is_ready:  # Wait until the 5-minute EMA is warmed up.
            return  # Do not evaluate backup setups yet.

        snapshot = BarSnapshot(  # Freeze the current 5-minute bar plus EMA into a simple record.
            end_time=bar.end_time,  # Store when the bar closed.
            open=bar.open,  # Store the bar open.
            high=bar.high,  # Store the bar high.
            low=bar.low,  # Store the bar low.
            close=bar.close,  # Store the bar close.
            volume=bar.volume,  # Store the bar volume.
            ema=float(self.ema5.current.value),  # Store the current 5-minute EMA value.
        )
        self._bars5.append(snapshot)  # Add the snapshot to the rolling 5-minute history.

        if not self.selected_in_scan or self.trade_taken_today or not self.two_minute_invalidated:  # Only consider backup entries after the primary setup failed.
            return  # Exit unless the symbol is scanned, not yet traded, and 2-minute logic is broken.

        if snapshot.close < snapshot.ema:  # A close below the 5-minute EMA invalidates the backup setup.
            self.five_minute_invalidated = True  # Mark the 5-minute setup as broken.
            if self.pending_timeframe == "5m":  # If a pending 5-minute trigger existed, it is no longer valid.
                self.pending_breakout_high = None  # Clear the stored breakout level.
                self.pending_timeframe = None  # Clear the trigger source tag.
            return  # Stop processing this 5-minute bar.

        if self.five_minute_invalidated:  # Once invalidated, do not allow fresh 5-minute setups later in the day.
            return  # Exit immediately.

        if len(self._bars5) < self.five_minute_support_bars:  # Require enough completed 5-minute bars before checking support.
            return  # Wait until enough history exists.

        if not self._support_held(self._bars5, self.five_minute_support_bars):  # Require consecutive 5-minute closes above the EMA.
            return  # Reject the backup setup if support has not held.

        if self.first_five_minute_pullback_consumed:  # Only allow the first qualified 5-minute pullback.
            return  # Ignore later pullbacks.

        if self._is_orderly_pullback(snapshot):  # Test whether the current 5-minute bar qualifies as the first orderly pullback.
            self.pending_breakout_high = snapshot.high  # Store the breakout level above this pullback bar.
            self.pending_timeframe = "5m"  # Tag the pending trigger as a 5-minute setup.
            self.first_five_minute_pullback_consumed = True  # Prevent more than one 5-minute pullback signal.

    def _support_held(self, bars: deque[BarSnapshot], count: int) -> bool:  # Check whether the most recent bars all closed above their EMA.
        if len(bars) < count:  # Guard against insufficient history.
            return False  # Support cannot be confirmed yet.
        recent = list(bars)[-count:]  # Slice the most recent N bars.
        return all(bar.close > bar.ema for bar in recent)  # Return True only if every recent close stayed above the EMA.

    def _is_orderly_pullback(self, bar: BarSnapshot) -> bool:  # Convert the discretionary pullback rule into explicit v1 checks.
        # Weekly support is omitted here because your rule does not yet define how to compute that level mechanically.
        if bar.close <= bar.ema:  # The pullback bar must recover and close back above the EMA.
            return False  # Reject bars that fail to reclaim the EMA.

        lower_pierce = (bar.ema - bar.low) / bar.ema  # Measure how far the low extended below the EMA, if at all.
        if lower_pierce < -self.pullback_pierce_limit:  # If the low stayed too far above the EMA, it did not really test support.
            return False  # Reject bars that never got close enough to the EMA.
        if lower_pierce > self.max_pullback_depth_from_ema:  # If the low pierced too deeply, the pullback is considered messy.
            return False  # Reject over-deep pullbacks.

        bar_range = (bar.high - bar.low) / bar.close  # Measure the total size of the bar relative to price.
        if bar_range > self.max_pullback_range_to_signal:  # Very large bars are treated as disorderly.
            return False  # Reject volatile pullback bars.

        return bar.low <= bar.ema * (1 + self.pullback_pierce_limit)  # Accept bars whose low touched or slightly pierced the EMA zone.

    def _session_minute_offset(self, dt: datetime) -> int:  # Convert a timestamp into minutes since the 9:30 a.m. open.
        return (dt.hour * 60 + dt.minute) - (9 * 60 + 30)  # Return zero at 9:30, one at 9:31, and so on.
