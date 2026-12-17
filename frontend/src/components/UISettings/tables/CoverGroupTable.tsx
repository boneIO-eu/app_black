import React, { useState, useMemo } from 'react';
import { useTranslation } from '../../../hooks/useTranslation';
import { useTableSort } from '@/hooks/useTableSort';
import TableActions from './TableActions';
import FilterInput from './FilterInput';
import { areaMatches } from './areaFilter';
import MobileCard from './MobileCard';
import SortableHeader, { ResetSortButton } from './SortableHeader';
import { Table, Td, Tr, Th, Thead, Tbody } from '@/components/ui/table';

interface Area {
  id: string;
  name: string;
}

/** A `cover_group` entry, as far as this table reads it. */
export interface CoverGroupRow {
  id?: string;
  name?: string;
  area?: string;
  /** Cover IDs in the group. */
  covers?: string[];
}

interface CoverGroupTableProps {
  items: CoverGroupRow[];
  allAreas: Area[];
  onEdit: (index: number) => void;
  onDelete: (index: number) => void;
}

const CoverBadges: React.FC<{ covers: string[]; size: 'xs' | 'sm' }> = ({ covers, size }) => (
  <div className="flex flex-wrap gap-1">
    {covers.map((id) => (
      <span key={id} className={`badge ${size === 'xs' ? 'badge-xs' : 'badge-sm'} badge-primary`}>{id}</span>
    ))}
  </div>
);

const CoverGroupTable: React.FC<CoverGroupTableProps> = ({ items, allAreas, onEdit, onDelete }) => {
  const { t } = useTranslation();
  const [filter, setFilter] = useState('');
  const { sortConfig, toggleSort, resetSort, sortItems, isSorted } = useTableSort('cover_group');

  const filteredItems = useMemo(() => {
    const indexed = items.map((item, originalIndex) => ({ item, originalIndex }));
    if (!filter.trim()) return indexed;
    const q = filter.toLowerCase();
    return indexed.filter(({ item }) =>
      item.name?.toLowerCase().includes(q) ||
      item.id?.toLowerCase().includes(q) ||
      (item.covers || []).some((c) => c.toLowerCase().includes(q)) ||
      areaMatches(item.area, allAreas, q));
  }, [items, filter, allAreas]);

  const sortedItems = useMemo(() => sortItems(filteredItems, {
    name: (item) => (item.name || item.id || '').toLowerCase(),
    covers: (item) => (item.covers || []).length,
    area: (item) => (allAreas.find((a) => a.id === item.area)?.name || item.area || '').toLowerCase(),
  }), [filteredItems, sortItems, allAreas]);

  const areaName = (area?: string) => (area ? allAreas.find((a) => a.id === area)?.name || area : '');

  return (
    <div className="space-y-2">
      <div className="flex items-center gap-2">
        <div className="flex-1">
          <FilterInput filter={filter} setFilter={setFilter} totalCount={items.length} filteredCount={sortedItems.length} />
        </div>
        <ResetSortButton isSorted={isSorted} onReset={resetSort} />
      </div>

      <div className="sm:hidden space-y-2">
        {sortedItems.map(({ item, originalIndex }) => (
          <MobileCard
            key={originalIndex}
            title={item.name || item.id || `Group ${originalIndex + 1}`}
            subtitle={item.name && item.id ? `ID: ${item.id}` : undefined}
            onEdit={() => onEdit(originalIndex)}
            onDelete={() => onDelete(originalIndex)}
            fields={[
              { label: t('covers.title'), value: <CoverBadges covers={item.covers || []} size="xs" /> },
              ...(item.area ? [{ label: t('outputs.area'), value: areaName(item.area) }] : []),
            ]}
          />
        ))}
      </div>

      <div className="hidden sm:block overflow-x-auto">
        <Table className="table table-zebra w-full">
          <Thead>
            <Tr>
              <SortableHeader column="name" sortConfig={sortConfig} onToggleSort={toggleSort}>{t('outputs.name')} / {t('outputs.id')}</SortableHeader>
              <SortableHeader column="covers" sortConfig={sortConfig} onToggleSort={toggleSort}>{t('covers.title')}</SortableHeader>
              <SortableHeader column="area" sortConfig={sortConfig} onToggleSort={toggleSort}>{t('outputs.area')}</SortableHeader>
              <Th>{t('outputs.actions')}</Th>
            </Tr>
          </Thead>
          <Tbody>
            {sortedItems.map(({ item, originalIndex }) => (
              <Tr key={originalIndex}>
                <Td>
                  <div className="font-medium">{item.name || item.id || `Group ${originalIndex + 1}`}</div>
                  {item.name && item.id && <div className="text-xs text-base-content/60">ID: {item.id}</div>}
                </Td>
                <Td><CoverBadges covers={item.covers || []} size="sm" /></Td>
                <Td>{areaName(item.area) || '-'}</Td>
                <Td>
                  <TableActions onEdit={() => onEdit(originalIndex)} onDelete={() => onDelete(originalIndex)} />
                </Td>
              </Tr>
            ))}
          </Tbody>
        </Table>
      </div>
    </div>
  );
};

export default CoverGroupTable;
