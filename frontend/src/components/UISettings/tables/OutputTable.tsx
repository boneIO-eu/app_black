import React, { useState, useMemo } from 'react';
import { useTranslation } from '../../../hooks/useTranslation';
import { useTableSort } from '@/hooks/useTableSort';
import TableActions from './TableActions';
import FilterInput from './FilterInput';
import { areaMatches } from './areaFilter';
import MobileCard from './MobileCard';
import SortableHeader, { ResetSortButton } from './SortableHeader';
import { Table, Td, Tr, Th, Thead, Tbody } from '@/components/ui/table';
import type { OutputEntity } from '@/types/config';
import { outputTypeBadge } from '../helpers/outputPicker';
interface Area {
  id: string;
  name: string;
}

/** Where the relay is: the board output, or the expander and pin it is wired to. */
const hardwareLabel = (item: OutputEntity): string | undefined => {
  if (item.boneio_output) return item.boneio_output.toUpperCase();
  if (!item.kind) return undefined;
  const chip = item.mcp_id || item.pcf_id || item.pca_id || item.kind;
  return item.pin !== undefined && item.pin !== null ? `${chip} · pin ${item.pin}` : chip;
};

interface OutputTableProps {
  items: OutputEntity[];
  allAreas: Area[];
  onEdit: (index: number) => void;
  onDelete: (index: number) => void;
}

const OutputTable: React.FC<OutputTableProps> = ({ items, allAreas, onEdit, onDelete }) => {
  const { t } = useTranslation();
  const [filter, setFilter] = useState('');
  const { sortConfig, toggleSort, resetSort, sortItems, isSorted } = useTableSort('output');


  // Filter items by name, id or boneio_output
  const filteredItems = useMemo(() => {
    if (!filter.trim()) return items.map((item, index) => ({ item, originalIndex: index }));
    const lowerFilter = filter.toLowerCase();
    return items
      .map((item, index) => ({ item, originalIndex: index }))
      .filter(({ item }) => 
        (item.name?.toLowerCase().includes(lowerFilter)) ||
        (item.id?.toLowerCase().includes(lowerFilter)) ||
        (item.boneio_output?.toLowerCase().includes(lowerFilter)) ||
        areaMatches(item.area, allAreas, lowerFilter)
      );
  }, [items, filter, allAreas]);

  // Sort filtered items
  const sortedItems = useMemo(() => {
    return sortItems(filteredItems, {
      name: (item) => (item.name || item.id || item.boneio_output || '').toLowerCase(),
      boneio_output: (item) => (hardwareLabel(item) || '').toLowerCase(),
      output_type: (item) => (item.output_type || '').toLowerCase(),
      area: (item) => {
        const area = allAreas.find(a => a.id === item.area);
        return (area?.name || item.area || '').toLowerCase();
      },
      // Assumes a single group name; a list (also valid config) would throw here.
      interlock_group: (item) => ((item.interlock_group as string | undefined) || '').toLowerCase(),
      restore_state: (item) => !!item.restore_state,
      momentary: (item) => !!(item.momentary_turn_on || item.momentary_turn_off),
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
          const isMomentary = item.momentary_turn_on || item.momentary_turn_off;
          const effectiveId = item.id || item.boneio_output;
          const displayName = item.name || effectiveId || `Item ${originalIndex + 1}`;
          const areaName = item.area 
            ? allAreas.find(a => a.id === item.area)?.name || item.area 
            : '';

          return (
            <MobileCard
              key={originalIndex}
              title={displayName}
              subtitle={hardwareLabel(item)}
              onEdit={() => onEdit(originalIndex)}
              onDelete={() => onDelete(originalIndex)}
              fields={[
                ...(item.output_type ? [{ label: t('outputs.output_type'), value: <span className="badge badge-info badge-xs">{outputTypeBadge(t, item.output_type)}</span> }] : []),
                ...(areaName ? [{ label: t('outputs.area'), value: areaName }] : []),
                ...(item.interlock_group ? [{ label: t('outputs.interlock_group'), value: <span className="badge badge-error badge-xs">{item.interlock_group}</span> }] : []),
                { label: t('outputs.restore_state'), value: item.restore_state ? <span className="badge badge-success badge-xs">{t('common.yes')}</span> : <span className="badge badge-ghost badge-xs">{t('common.no')}</span> },
                ...(isMomentary ? [{ label: t('outputs.momentary'), value: <span className="badge badge-warning badge-xs">{t('common.yes')}</span> }] : []),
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
              <SortableHeader column="boneio_output" sortConfig={sortConfig} onToggleSort={toggleSort}>{t('outputs.boneio_output')}</SortableHeader>
              <SortableHeader column="output_type" sortConfig={sortConfig} onToggleSort={toggleSort}>{t('outputs.output_type')}</SortableHeader>
              <SortableHeader column="area" sortConfig={sortConfig} onToggleSort={toggleSort}>{t('outputs.area')}</SortableHeader>
              <SortableHeader column="interlock_group" sortConfig={sortConfig} onToggleSort={toggleSort}>{t('outputs.interlock_group')}</SortableHeader>
              <SortableHeader column="restore_state" sortConfig={sortConfig} onToggleSort={toggleSort}>{t('outputs.restore_state')}</SortableHeader>
              <SortableHeader column="momentary" sortConfig={sortConfig} onToggleSort={toggleSort}>{t('outputs.momentary')}</SortableHeader>
              <Th>{t('outputs.actions')}</Th>
            </Tr>
          </Thead>
          <Tbody>
            {sortedItems.map(({ item, originalIndex }) => {
              const isMomentary = item.momentary_turn_on || item.momentary_turn_off;
              const effectiveId = item.id || item.boneio_output;
              const displayName = item.name || effectiveId || `Item ${originalIndex + 1}`;
              const areaName = item.area 
                ? allAreas.find(a => a.id === item.area)?.name || item.area 
                : '-';

              return (
                <Tr key={originalIndex}>
                  <Td>
                    <div>
                      <div className="font-medium">{displayName}</div>
                      {item.name && effectiveId && (
                        <div className="text-xs text-base-content/60">ID: {effectiveId}</div>
                      )}
                    </div>
                  </Td>
                  <Td>{hardwareLabel(item) || '-'}</Td>
                  <Td>
                    {item.output_type ? (
                      <span className="badge badge-info badge-sm">{outputTypeBadge(t, item.output_type)}</span>
                    ) : (
                      '-'
                    )}
                  </Td>
                  <Td>{areaName}</Td>
                  <Td>
                    {item.interlock_group ? (
                      <span className="badge badge-error badge-sm" title={`Interlock: ${item.interlock_group}`}>
                        {item.interlock_group}
                      </span>
                    ) : (
                      <span className="text-base-content/40">-</span>
                    )}
                  </Td>
                  <Td>
                    {item.restore_state !== undefined ? (
                      item.restore_state ? (
                        <span className="badge badge-success badge-sm">{t('common.yes')}</span>
                      ) : (
                        <span className="badge badge-ghost badge-sm">{t('common.no')}</span>
                      )
                    ) : (
                      '-'
                    )}
                  </Td>
                  <Td>
                    {isMomentary ? (
                      <span className="badge badge-warning badge-sm">{t('common.yes')}</span>
                    ) : (
                      <span className="badge badge-ghost badge-sm">{t('common.no')}</span>
                    )}
                  </Td>
                  <Td>
                    <TableActions
                      onEdit={() => onEdit(originalIndex)}
                      onDelete={() => onDelete(originalIndex)}
                      editTitle={t('outputs.edit')}
                      deleteTitle={t('outputs.delete')}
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

export default OutputTable;
