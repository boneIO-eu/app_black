import React, { memo, useRef, useCallback, useState } from "react";
import { MdBlinds, MdBlindsClosed } from "react-icons/md";
import { FaChevronDown, FaChevronUp } from "react-icons/fa";
import { formatTimestamp } from '../utils/formatters';
import { FaStop } from 'react-icons/fa';
import { LuArrowDownNarrowWide, LuArrowUpNarrowWide, LuArrowDownLeft, LuArrowUpRight } from "react-icons/lu";
import { CoverState } from "@/hooks/useWebSocket";
import { useTranslation } from '@/hooks/useTranslation';
import { cn } from "@/lib/utils";
import RangeSlider from './RangeSlider';
import { openOnContextMenu, suppressNextPointerRelease } from '@/utils/longPress';

/** What the card asks for; the last two with a value from 0 to 100. */
export type CoverCommand = 'open' | 'stop' | 'close' | 'set_position' | 'set_tilt';

/** Whether the cover is on another device: that one may not tell that it moves. */
export const isRemoteCover = (cover: CoverState) => !!cover.remote_target || cover.id.startsWith('remote_');

interface CoverItemProps {
  cover: CoverState;
  action: (id: string, name: string, action: CoverCommand, value?: number) => void;
  isGrid: boolean;
  error: string | null;
  onLongPress?: (cover: CoverState) => void;
  /** Inside the long-press card, which already shows the name. */
  embedded?: boolean;
  /** Live states to look a group's members up in; a member missing here is shown greyed out. */
  memberStates?: CoverState[];
}

const CoverItem: React.FC<CoverItemProps> = memo(({ cover, action, isGrid, error, onLongPress, embedded = false, memberStates = [] }) => {
  const { t } = useTranslation();
  const [showMembers, setShowMembers] = useState(false);

  // Long press handling
  const longPressTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const isLongPress = useRef(false);

  const handlePressStart = (e: React.MouseEvent | React.TouchEvent) => {
    if (!onLongPress) return;
    // Don't trigger long press when interacting with sliders
    const target = e.target as HTMLElement;
    if (target.tagName === 'INPUT' && (target as HTMLInputElement).type === 'range') return;
    isLongPress.current = false;
    longPressTimer.current = setTimeout(() => {
      isLongPress.current = true;
      suppressNextPointerRelease();
      onLongPress(cover);
    }, 500);
  };

  const handlePressEnd = () => {
    if (longPressTimer.current) {
      clearTimeout(longPressTimer.current);
      longPressTimer.current = null;
    }
  };

  // Main position slider
  const Icon = cover.state === 'open' ? MdBlinds : MdBlindsClosed;
  const isVenetian = cover.kind === 'venetian';
  // A remote cover whose device is off the bus, or a group with no member to reach.
  const unavailable = cover.available === false;
  const blocked = error !== null || unavailable;

  // Nothing told its position yet: it may be anywhere, and moving.
  const unknown = cover.state === 'unknown';
  const mayMove = unknown || [cover, ...memberStates.filter((m) => cover.members?.includes(m.id))].some(isRemoteCover);

  const handlePositionChange = useCallback(
    (value: number) => action(cover.id, cover.name, 'set_position', value), [action, cover.id, cover.name]);
  const handleTiltChange = useCallback(
    (value: number) => action(cover.id, cover.name, 'set_tilt', value), [action, cover.id, cover.name]);

  return (
    <div
      className={`stg-inset ${onLongPress ? 'stg-inset-interactive cursor-pointer select-none' : ''} p-4 ${isGrid ? '' : 'flex justify-between items-center'} ${unavailable ? 'opacity-60' : ''}`}
      onMouseDown={handlePressStart}
      onMouseUp={handlePressEnd}
      onMouseLeave={handlePressEnd}
      onTouchStart={handlePressStart}
      onTouchMove={handlePressEnd}
      onTouchEnd={handlePressEnd}
      onContextMenu={onLongPress ? openOnContextMenu(() => { handlePressEnd(); onLongPress(cover); }) : undefined}
      style={onLongPress ? { WebkitTouchCallout: 'none' } : undefined}
      title={onLongPress ? t('outputs.long_press_to_edit') : undefined}
    >
      {!embedded && (
        <div className={`flex items-center justify-between gap-2 min-w-0 ${isGrid ? 'mb-3' : ''}`}>
          <div className="flex items-center gap-2 min-w-0">
            <Icon className={`text-xl shrink-0 ${cover.state === 'open' ? 'text-yellow-400' : 'text-gray-400'}`} />
            <span className="text-lg truncate" title={cover.name}>{cover.name}</span>
          </div>
        </div>
      )}
      <div className={`${isGrid ? (embedded ? '' : 'mt-3') : 'flex flex-col items-end gap-2 min-w-64'}`}>
        {/* Five of them on a venetian: they share the width of a narrow card. */}
        <div className="flex gap-2 w-full">
          <button
            className="flex-1 min-w-0 max-w-14 flex justify-center px-2 py-1 bg-blue-500 hover:bg-blue-600 text-white rounded-md disabled:opacity-50 disabled:cursor-not-allowed"
            onClick={() => action(cover.id, cover.name, 'open')}
            title={t('covers.open')}
            aria-label={t('covers.open')}
            disabled={blocked || cover.current_operation === 'opening' || (cover.state === 'open' && cover.position === 100)}
          >
            <LuArrowUpNarrowWide />
          </button>
          <button
            className="flex-1 min-w-0 max-w-14 flex justify-center px-2 py-1 bg-gray-500 hover:bg-gray-600 text-white rounded-md disabled:opacity-50 disabled:cursor-not-allowed"
            onClick={() => action(cover.id, cover.name, 'stop')}
            title={t('covers.stop')}
            aria-label={t('covers.stop')}
            disabled={!mayMove && (blocked || cover.current_operation === 'idle')}
          >
            <FaStop />
          </button>
          <button
            className="flex-1 min-w-0 max-w-14 flex justify-center px-2 py-1 bg-blue-500 hover:bg-blue-600 text-white rounded-md disabled:opacity-50 disabled:cursor-not-allowed"
            onClick={() => action(cover.id, cover.name, 'close')}
            title={t('covers.close')}
            aria-label={t('covers.close')}
            // A venetian down at 0% with open slats can still close them.
            disabled={blocked || cover.current_operation === 'closing' || (cover.state === 'closed' && cover.position === 0 && !cover.tilt)}
          >
            <LuArrowDownNarrowWide />
          </button>
          {isVenetian &&
            (<>
              <button
                className="flex-1 min-w-0 max-w-14 flex justify-center px-2 py-1 bg-purple-500 hover:bg-purple-600 text-white rounded-md disabled:opacity-50 disabled:cursor-not-allowed"
                onClick={() => handleTiltChange(0)}
                disabled={blocked || cover.current_operation !== 'idle'}
                title={t('covers.tilt_down')}
              >
                <LuArrowDownLeft />
              </button>
              <button
                className="flex-1 min-w-0 max-w-14 flex justify-center px-2 py-1 bg-purple-500 hover:bg-purple-600 text-white rounded-md disabled:opacity-50 disabled:cursor-not-allowed"
                onClick={() => handleTiltChange(100)}
                disabled={blocked || cover.current_operation !== 'idle'}
                title={t('covers.tilt_up')}
              >
                <LuArrowUpRight />
              </button>
            </>)
          }
        </div>

        {/* Position slider */}
        <RangeSlider
          value={cover.position}
          min={0}
          max={100}
          onChange={handlePositionChange}
          disabled={blocked || cover.supports_position === false || cover.current_operation !== 'idle'}
          variant="primary"
          size="sm"
          showEdgeLabels
          minLabel="0%"
          maxLabel="100%"
          withContainer
          className="mt-3"
        />

        {/* TiltBar pod głównym sliderem */}
        {isVenetian && (
          <RangeSlider
            value={cover.tilt ?? 0}
            min={0}
            max={100}
            onChange={handleTiltChange}
            disabled={blocked || cover.current_operation !== 'idle'}
            variant="accent"
            size="xs"
            formatValue={(v) => (unknown && v === 0 ? t('covers.tilt') : `${t('covers.tilt')}: ${v}%`)}
            withContainer={false}
            className="mt-1 -mb-1"
            inputStyle={{
              width: '100%',
              background: 'repeating-linear-gradient(90deg, #eee, #eee 8px, #fff 8px, #fff 16px)'
            }}
          />
        )}

        {/* Labels below sliders */}
        <div className="flex justify-between text-xs text-gray-500 my-1 w-full px-2">
          <span>{t('covers.close')}</span>
          <span>{t('covers.open')}</span>
        </div>

        <div className={cn(isGrid ? "flex mt-2" : "w-full flex mt-2")}>
          <p className="text-gray-500 text-xs">
            {formatTimestamp(cover.timestamp)}
          </p>
          <div className={cn(isGrid ? "shrink-0 flex flex-col items-end gap-0.5" : "shrink-0 flex flex-row items-end gap-0.5")}>
            <span className="text-xs whitespace-nowrap bg-gray-200 text-gray-700 px-2 py-0.5 rounded-full">
              {unavailable
                ? t('covers.unavailable')
                : unknown
                ? t('covers.unknown')
                : `${cover.current_operation ? t(`covers.${cover.current_operation}`) : t('covers.idle')} (${cover.position ?? 0}%)`}
            </span>
            {isVenetian && !unknown && <span className="text-xs whitespace-nowrap bg-gray-200 text-gray-700 px-2 py-0.5 rounded-full">
              {t('covers.tilt')} ({cover.tilt}%)
            </span>}
          </div>
        </div>
        {cover.members && (
          <button
            type="button"
            className="btn btn-outline btn-sm mt-3"
            aria-expanded={showMembers}
            aria-label={t('covers.show_members')}
            onMouseDown={(e) => e.stopPropagation()}
            onTouchStart={(e) => e.stopPropagation()}
            onContextMenu={(e) => e.stopPropagation()}
            onClick={() => setShowMembers((v) => !v)}
          >
            {showMembers ? <FaChevronUp /> : <FaChevronDown />}
            {t('covers.members', { count: cover.members.length })}
          </button>
        )}
        {cover.members && showMembers && (
          // Compact rows: each member also has its own tile to drive it from.
          <ul className="mt-2 space-y-1 w-full">
            {cover.members.map((id) => {
              const member = memberStates.find((m) => m.id === id);
              // No state: the member is offline or unknown to the controller.
              const off = !member || member.available === false;
              return (
                <li
                  key={id}
                  data-testid={`cover-member-${id}`}
                  className={cn('flex items-center justify-between gap-2 text-sm', off && 'opacity-50')}
                >
                  <span className="truncate" title={member?.name ?? id}>{member?.name ?? id}</span>
                  <span className="text-xs whitespace-nowrap bg-gray-200 text-gray-700 px-2 py-0.5 rounded-full">
                    {off
                      ? t('covers.unavailable')
                      : member.state === 'unknown'
                      ? t('covers.unknown')
                      // At rest the position alone, to leave the name room in a narrow tile.
                      : !member.current_operation || member.current_operation === 'idle'
                        ? `${member.position ?? 0}%`
                        : `${t(`covers.${member.current_operation}`)} (${member.position ?? 0}%)`}
                  </span>
                </li>
              );
            })}
          </ul>
        )}
      </div>
    </div>
  );
});

export default CoverItem;
