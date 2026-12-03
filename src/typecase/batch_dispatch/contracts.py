from dataclasses import dataclass, field


CONTENDED = 'BATCH_DRAWER_CONTENDED'


@dataclass(frozen=True)
class Claim:
    """一个抽屉在某个借用时段内的占用声明。"""

    drawer: str
    opens: int
    closes: int
    owner: str

    def overlaps(self, other):
        # 借用窗口采用左闭右开，端点相接不算争抢。
        return self.drawer == other.drawer and self.opens < other.closes and other.opens < self.closes


@dataclass(frozen=True)
class TicketOptions:
    """一张借用单通过全部业务裁决后可出具的抽屉候选。"""

    request: str
    opens: int
    closes: int
    order: int
    drawers: tuple[str, ...]
    decisions: tuple = field(default_factory=tuple)

    @property
    def scarcity(self):
        # 候选抽屉越少的单越紧：孤模单优先于宽松单，打破纯到达次序。
        return len(self.drawers)


@dataclass(frozen=True)
class Allocation:
    """整批分配结果，按借用单 request 键索引。"""

    granted: dict = field(default_factory=dict)
    lost: dict = field(default_factory=dict)
    fixed_claims: tuple = field(default_factory=tuple)
    order: tuple = field(default_factory=tuple)

    def manifest_for(self, request):
        granted = tuple(sorted(self.granted.get(request, ())))
        lost = tuple(sorted(self.lost.get(request, ())))
        return {'granted_drawers': granted, 'contended_drawers': lost,
                'considered_drawers': tuple(sorted(set(granted) | set(lost))),
                'batch_position': self.order.index(request) if request in self.order else None}
