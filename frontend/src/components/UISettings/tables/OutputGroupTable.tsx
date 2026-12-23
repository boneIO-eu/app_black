import React, { useState, useMemo } from 'react';
import { useTranslation } from '../../../hooks/useTranslation';
import { useTableSort } from '@/hooks/useTableSort';
import TableActions from './TableActions';
import FilterInput from './FilterInput';
import { areaMatches } from './areaFilter';
import MobileCard from './MobileCard';
import SortableHeader, { ResetSortButton } from './SortableHeader';
import { Table, Td, Tr, Th, Thead, Tbody } from '@/components/ui/table';
import type { CoverEntity } from '@/types/config';
import { outputTypeBadge } from '../helpers/outputPicker';

interface Area {
  id: string;
  name: string;
}

/** An `output_group` entry, as far as this table reads it. */
export interface OutputGroupRow {
  id?: string;
  name?: string;
  area?: string;
  /** Output IDs in the group. */
  outputs?: string[];
  output_type?: string;
  all_on_behaviour?: boolean;
}

/** How many outputs a desktop row shows before folding the rest into "+N". */
const VISIBLE_OUTPUTS = 4;

/**
 * The group's outputs as badges, in pin order. With a limit, the overflow
 * folds into a "+N" badge that unfolds the row on click and lists the hidden
 * pins on hover.
 */
const OutputBadges: React.FC<{
  outputs: string[];
  coverRelayIds: Set<string>;
  size: 'xs' | 'sm';
  limit?: number;
}> = ({ outputs, coverRelayIds, size, limit }) => {
  const { t } = useTranslation();
  const [expanded, setExpanded] = useState(false);

  const sorted = useMemo(
    () => [...outputs].sort((a, b) => a.localeCompare(b, undefined, { numeric: true })),
    [outputs],
  );
  const folds = limit !== undefined && sorted.length > limit + 1;
  const shown = folds && !expanded ? sorted.slice(0, limit) : sorted;
  const hidden = folds ? sorted.slice(limit) : [];

  return (
    <div className="flex flex-wrap gap-1">
      {shown.map((output) => {
        const isCoverRelay = coverRelayIds.has(output.toUpperCase());
        return (
          <span
            key={output}
            className={`badge ${size === 'xs' ? 'badge-xs' : 'badge-sm'} uppercase ${isCoverRelay ? 'badge-warning line-through opacity-60' : 'badge-primary'}`}
            title={isCoverRelay ? t('groups.output_used_as_cover') : undefined}
          >
            {output}{isCoverRelay ? ' ⚠' : ''}
          </span>
        );
      })}
      {folds && (
        <button
          type="button"
          className={`badge ${size === 'xs' ? 'badge-xs' : 'badge-sm'} badge-ghost cursor-pointer hover:bg-base-300`}
          onClick={() => setExpanded(!expanded)}
          title={expanded ? undefined : hidden.join(', ')}
        >
          {expanded ? '−' : `+${hidden.length}`}
        </button>
      )}
    </div>
  );
};

interface OutputGroupTableProps {
  items: OutputGroupRow[];
  allAreas: Area[];
  allCovers?: CoverEntity[];
  onEdit: (index: number) => void;
  onDelete: (index: number) => void;
}

const OutputGroupTable: React.FC<OutputGroupTableProps> = ({ items, allAreas, allCovers = [], onEdit, onDelete }) => {
  const { t } = useTranslation();
  const [filter, setFilter] = useState('');

  // Build set of output IDs used as cover relays
  const coverRelayIds = useMemo(() => {
    const ids = new Set<string>();
    allCovers.forEach((cover) => {
      if (cover.open_relay) ids.add(cover.open_relay.toUpperCase());
      if (cover.close_relay) ids.add(cover.close_relay.toUpperCase());
    });
    return ids;
  }, [allCovers]);
  const { sortConfig, toggleSort, resetSort, sortItems, isSorted } = useTableSort('output_group');

  const filteredItems = useMemo(() => {
    if (!filter.trim()) return items.map((item, index) => ({ item, originalIndex: index }));
    const lowerFilter = filter.toLowerCase();
    return items
      .map((item, index) => ({ item, originalIndex: index }))
      .filter(({ item }) => {
        const outputs = Array.isArray(item.outputs) ? item.outputs : [];
        return (
          (item.name?.toLowerCase().includes(lowerFilter)) ||
          (item.id?.toLowerCase().includes(lowerFilter)) ||
          outputs.some((o: string) => o.toLowerCase().includes(lowerFilter)) ||
          areaMatches(item.area, allAreas, lowerFilter)
        );
      });
  }, [items, filter, allAreas]);

  // Sort filtered items
  const sortedItems = useMemo(() => {
    return sortItems(filteredItems, {
      name: (item) => (item.name || item.id || '').toLowerCase(),
      outputs: (item) => (Array.isArray(item.outputs) ? item.outputs.length : 0),
      output_type: (item) => (item.output_type || 'switch').toLowerCase(),
      area: (item) => {
        const area = allAreas.find(a => a.id === item.area);
        return (area?.name || item.area || '').toLowerCase();
      },
      all_on_behaviour: (item) => !!item.all_on_behaviour,
    });
  }, [filteredItems, sortItems, allAreas]);

  return (
    <div className="space-y-2">
      <div className="flex items-center gap-2">
        <div className="flex-1">
          <FilterInput 
            filter={filter} 
            setFilter={setFilter} 
            totalCount={items.length} 
            filteredCount={sortedItems.length} 
          />
        </div>
        <ResetSortButton isSorted={isSorted} onReset={resetSort} />
      </div>

      {/* Mobile card view */}
      <div className="sm:hidden space-y-2">
        {sortedItems.map(({ item, originalIndex }) => {
          const outputs = Array.isArray(item.outputs) ? item.outputs : [];
          const displayName = item.name || item.id || `Group ${originalIndex + 1}`;
          const areaName = item.area 
            ? allAreas.find(a => a.id === item.area)?.name || item.area 
            : '';

          return (
            <MobileCard
              key={originalIndex}
              title={displayName}
              subtitle={item.name && item.id ? `ID: ${item.id}` : undefined}
              onEdit={() => onEdit(originalIndex)}
              onDelete={() => onDelete(originalIndex)}
              fields={[
                { label: t('outputs.title'), value: outputs.length > 0 ? (
                  <OutputBadges outputs={outputs} coverRelayIds={coverRelayIds} size="xs" />
                ) : <span className="text-warning text-xs">{t('array_table_widget.no_outputs')}</span> },
                { label: t('outputs.output_type'), value: <span className="badge badge-info badge-xs">{outputTypeBadge(t, item.output_type || 'switch')}</span> },
                ...(areaName ? [{ label: t('outputs.area'), value: areaName }] : []),
              ]}
            />
          );
        })}
      </div>

      {/* Desktop table view */}
      <div className="hidden sm:block overflow-x-auto">
      <Table className="table table-zebra w-full">
          <Thead>
            <Tr>
              <SortableHeader column="name" sortConfig={sortConfig} onToggleSort={toggleSort}>{t('outputs.name')} / {t('outputs.id')}</SortableHeader>
              <SortableHeader column="outputs" sortConfig={sortConfig} onToggleSort={toggleSort}>{t('outputs.title')}</SortableHeader>
              <SortableHeader column="output_type" sortConfig={sortConfig} onToggleSort={toggleSort}>{t('outputs.output_type')}</SortableHeader>
              <SortableHeader column="area" sortConfig={sortConfig} onToggleSort={toggleSort}>{t('outputs.area')}</SortableHeader>
              <SortableHeader column="all_on_behaviour" sortConfig={sortConfig} onToggleSort={toggleSort}>{t('groups.all_on_behaviour')}</SortableHeader>
              <Th>{t('outputs.actions')}</Th>
            </Tr>
          </Thead>
        <Tbody>
          {sortedItems.map(({ item, originalIndex }) => {
            const outputs = Array.isArray(item.outputs) ? item.outputs : [];
            const displayName = item.name || item.id || `Group ${originalIndex + 1}`;
            const areaName = item.area 
              ? allAreas.find(a => a.id === item.area)?.name || item.area 
              : '-';

            return (
              <Tr key={originalIndex}>
                <Td>
                  <div>
                    <div className="font-medium">{displayName}</div>
                    {item.name && item.id && (
                      <div className="text-xs text-base-content/60">ID: {item.id}</div>
                    )}
                  </div>
                </Td>
                <Td>
                  {outputs.length > 0 ? (
                    <OutputBadges outputs={outputs} coverRelayIds={coverRelayIds} size="sm" limit={VISIBLE_OUTPUTS} />
                  ) : (
                    <span className="text-warning">{t('array_table_widget.no_outputs')}</span>
                  )}
                </Td>
                <Td>
                  {item.output_type ? (
                    <span className="badge badge-info badge-sm">{outputTypeBadge(t, item.output_type)}</span>
                  ) : (
                    <span className="badge badge-info badge-sm">{outputTypeBadge(t, 'switch')}</span>
                  )}
                </Td>
                <Td>{areaName}</Td>
                <Td>
                  {item.all_on_behaviour ? (
                    <span className="badge badge-success badge-sm">{t('common.yes')}</span>
                  ) : (
                    <span className="badge badge-ghost badge-sm">{t('common.no')}</span>
                  )}
                </Td>
                <Td>
                  <TableActions
                    onEdit={() => onEdit(originalIndex)}
                    onDelete={() => onDelete(originalIndex)}
                  />
                </Td>
              </Tr>
            );
          })}
        </Tbody>
      </Table>
      </div>
    </div>
  );
};

export default OutputGroupTable;
