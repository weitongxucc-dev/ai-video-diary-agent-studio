import 'package:flutter/material.dart';
import '../data/transfer_controller.dart';
import '../data/mobile_transfer.dart';

class TransferStatusList extends StatelessWidget {
  const TransferStatusList({super.key, required this.controller, this.batch});
  final List<TransferDraft>? batch;
  final TransferController controller;
  @override
  Widget build(BuildContext context) {
    if (controller.store.accessError != null) {
      return const Text('请重新连接电脑并核对账号，再查看传输记录。');
    }
    final entries = batch ?? controller.drafts;
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        if (controller.restoring || controller.busy)
          const LinearProgressIndicator(),
        if (controller.error != null)
          Padding(
            padding: const EdgeInsets.symmetric(vertical: 10),
            child: Text(
              _transferHint(controller.error!),
              style: const TextStyle(color: Color(0xffa33a3a)),
            ),
          ),
        ...entries.map((draft) {
          final receipt = draft.receipt;
          final active = controller.activeId == draft.requestId;
          final label = switch ((draft.isCancelled, receipt?.state)) {
            (true, _) when receipt == null => '已取消发送',
            (true, _) => '已取消接收',
            (_, 'completed') => '电脑已入库',
            (_, 'received') => '电脑已核验完整文件，待入库',
            (_, 'receiving') => '电脑正在接收，尚未完成',
            (_, 'declared') => '等待发送',
            (_, 'failed') =>
              receipt?.restartFromZero == true ? '接收失败，可重新发送' : '接收失败',
            _ => '保存在手机，等待确认',
          };
          return Padding(
            padding: const EdgeInsets.symmetric(vertical: 10),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Text(
                  draft.filename,
                  style: const TextStyle(fontWeight: FontWeight.w500),
                ),
                const SizedBox(height: 5),
                Text(
                  draft.cancellationPending ? '取消结果待确认' : label,
                  style: const TextStyle(
                    fontSize: 12,
                    color: Color(0xff697183),
                  ),
                ),
                if (!draft.cancellationPending &&
                    receipt?.error?['message'] is String)
                  Text(
                    _transferHint(receipt!.error!['message'] as String),
                    style: const TextStyle(
                      fontSize: 12,
                      color: Color(0xffa33a3a),
                    ),
                  ),
                if (!draft.cancellationPending &&
                    active &&
                    controller.sentBytes > 0)
                  Text(
                    '已发送 ${(100 * controller.sentBytes / draft.byteLength).floor()}%，等待电脑核验',
                    style: const TextStyle(fontSize: 12),
                  ),
                if (draft.observedAt != null)
                  Text(
                    '更新于 ${draft.observedAt!.toLocal().toString().substring(0, 16)}',
                    style: const TextStyle(
                      fontSize: 11,
                      color: Color(0xff697183),
                    ),
                  ),
                if (draft.cancellationPending)
                  Wrap(
                    children: [
                      OutlinedButton(
                        onPressed: controller.busy || controller.restoring
                            ? null
                            : () => controller.checkCancellation(draft),
                        child: const Text('查询取消结果'),
                      ),
                      TextButton(
                        onPressed: controller.busy || controller.restoring
                            ? null
                            : () => controller.cancel(draft),
                        child: const Text('再次取消发送'),
                      ),
                    ],
                  )
                else if (!draft.isCancelled && receipt?.state != 'completed')
                  Align(
                    alignment: Alignment.centerRight,
                    child: TextButton(
                      onPressed: controller.busy && !active
                          ? null
                          : () => controller.cancel(draft),
                      child: Text(controller.busy ? '停止传输' : '取消发送'),
                    ),
                  ),
              ],
            ),
          );
        }),
        if (entries.any(
          (draft) =>
              !draft.cancellationPending &&
              !draft.isCancelled &&
              draft.receipt?.state != 'completed',
        ))
          OutlinedButton(
            onPressed: controller.busy || controller.restoring
                ? null
                : batch == null
                ? controller.resumeAll
                : controller.resumeBatch,
            child: const Text('查询结果并继续发送'),
          ),
      ],
    );
  }

  String _transferHint(String message) => switch (message) {
    '原工作区素材目录不可用，请先恢复原目录。' => '请在电脑素材库检查接收目录和工作区绑定，再继续发送。',
    '主机接收磁盘余量尚未准备，请先在主机完成设备配置。' => '请在电脑完成接收设置，再继续发送。',
    '原素材盘余量不足，未接收文件。' => '电脑素材盘空间不足，请清理后继续发送。',
    '请在电脑的「素材库 → 导入素材 → 从接收目录或链接导入」中核对目录，点「确认接入」后继续发送。' ||
    '素材文件已经变化，原请求没有重发，请重新选择新文件。' ||
    '素材没有可读取的本地文件，请重新选择。' ||
    '无法读取发送记录，原素材仍保留在手机。' ||
    '素材读取或发送记录保存失败，尚未开始发送。' ||
    '无法读取手机里的视频，请重新选择。' ||
    '无法核对上次的发送记录，请在进度页查询。' ||
    '请先连接自己的电脑。' ||
    '无法保存取消记录，请再次取消发送。' ||
    '暂时无法核对取消结果，请稍后再查询。' => message,
    _ => '请检查电脑连接和接收设置，再查询传输结果。',
  };
}
