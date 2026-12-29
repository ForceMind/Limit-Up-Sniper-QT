from app.services.log_buffer import _translate


def test_apscheduler_patterns_translated():
    assert _translate(
        'Job "start_scheduler.<locals>._barnn_scoring_job (trigger: cron[hour=10])" '
        "executed successfully") == "任务「NN每日打分调仓」执行成功"
    assert _translate(
        'Running job "start_scheduler.<locals>._intraday_signal_job (trigger: x)" '
        "(scheduled at ...)").startswith("开始执行任务「盘中信号轮询」")
    assert _translate('Added job "start_scheduler.<locals>._barnn_archive_job" '
                      'to job store "default"') == "已注册任务「NN当日bar归档」"
    assert _translate("Scheduler started") == "调度器已启动"
    assert "错过执行时间" in _translate(
        'Run time of job "x.<locals>._j (trigger: c)" was missed by 0:00:05')


def test_non_matching_passthrough():
    assert _translate("barnn 每日打分完成: 4590股") == "barnn 每日打分完成: 4590股"
    assert _translate("随便的中文日志") == "随便的中文日志"


def test_additional_apscheduler_patterns():

    assert "跳过本轮" in _translate(
        'Execution of job "x.<locals>._j (trigger: c)" skipped: '
        "maximum number of running instances reached (1)")
    assert _translate("Paused scheduler job processing") == "调度器已暂停"
    assert _translate("Resumed scheduler job processing") == "调度器已恢复"
    assert "提交执行器失败" in _translate('Error submitting job "a.<locals>._b (t)" to executor "default"')
    assert _translate("Error notifying listener") == "调度监听器通知失败"
    assert "暂存" in _translate("Adding job tentatively -- it will be properly scheduled...")


def test_job_name_chinese_mapping():

    from app.services.log_buffer import _job_cn
    assert _job_cn("start_scheduler.<locals>._intraday_signal_job (trigger: x)") == "盘中信号轮询"
    assert _job_cn("start_scheduler.<locals>._barnn_neurons_job") == "神经元透视生成"
    assert _job_cn("x.<locals>._unknown_job") == "_unknown_job"
